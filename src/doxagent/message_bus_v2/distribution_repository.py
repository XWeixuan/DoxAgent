"""Durable shared intake and per-ticker distribution state in the Bus SQLite."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

from doxagent.content_enrichment.schema import EnrichmentJob

from .admission import AdmissionContext, evaluate_admission
from .repository import MessageBusV2Repository
from .schema import (
    RawMessageInput,
    SourceDefinition,
    TickerSourceBinding,
    canonical_json,
    new_id,
    sha256_text,
    utc_now,
)


def _complete_body_required(source: SourceDefinition) -> bool:
    return bool(source.distribution_policy and source.distribution_policy.require_complete_body)


def _complete_body_verified(message: RawMessageInput) -> bool:
    metadata = message.metadata
    completion = metadata.get("v2_body_completion", {})
    enrichment = metadata.get("media_enrichment", {})
    return bool(
        (message.body or "").strip()
        and isinstance(completion, dict)
        and completion.get("succeeded") is True
        and isinstance(enrichment, dict)
        and enrichment.get("outcome") in {"FULL", "SHORT_FULL"}
    )


def _delivery_state(body_state: str) -> str:
    if body_state == "WAIT_BODY":
        return "WAIT_BODY"
    if body_state == "READY":
        return "PENDING"
    return body_state


def _admission_reason(message: RawMessageInput, admission: dict[str, Any]) -> str | None:
    return evaluate_admission(
        message.published_at,
        AdmissionContext.model_validate(admission),
        utc_now(),
        message.publication_time_basis,
    )


class DistributionRepository:
    def __init__(self, bus: MessageBusV2Repository) -> None:
        self.bus = bus
        if not getattr(bus, 'initialize', True):
            return
        with bus.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS distribution_runs (
                    run_id TEXT PRIMARY KEY, work_key TEXT NOT NULL UNIQUE,
                    source_id TEXT NOT NULL, source_json TEXT NOT NULL,
                    mode TEXT NOT NULL, window_start TEXT, cutoff TEXT,
                    checkpoint_json TEXT NOT NULL, roster_json TEXT NOT NULL,
                    status TEXT NOT NULL, coverage TEXT NOT NULL,
                    claim_token TEXT, lease_until TEXT, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS distribution_articles (
                    article_id TEXT PRIMARY KEY, article_key TEXT NOT NULL,
                    input_version TEXT NOT NULL, source_id TEXT NOT NULL,
                    original_json TEXT NOT NULL, enriched_json TEXT,
                    content_version TEXT, body_state TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                    UNIQUE(article_key,input_version)
                );
                CREATE TABLE IF NOT EXISTS distribution_observations (
                    run_id TEXT NOT NULL, article_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL, PRIMARY KEY(run_id,article_id)
                );
                CREATE TABLE IF NOT EXISTS distribution_decisions (
                    decision_id TEXT PRIMARY KEY, article_id TEXT NOT NULL,
                    content_version TEXT NOT NULL, ticker TEXT NOT NULL,
                    terms_revision INTEGER NOT NULL, classifier_version TEXT NOT NULL,
                    regex_result INTEGER NOT NULL, jev_result REAL,
                    jev_attempts INTEGER NOT NULL, error_code TEXT,
                    final_result TEXT NOT NULL, created_at TEXT NOT NULL,
                    UNIQUE(article_id,content_version,ticker,terms_revision,classifier_version)
                );
                CREATE TABLE IF NOT EXISTS distribution_deliveries (
                    delivery_id TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    article_id TEXT NOT NULL, ticker TEXT NOT NULL,
                    binding_json TEXT NOT NULL, terms_revision INTEGER NOT NULL,
                    admission_json TEXT NOT NULL, state TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, claim_token TEXT,
                    lease_until TEXT, result_json TEXT, created_at TEXT NOT NULL,
                    UNIQUE(run_id,article_id,ticker)
                );
                CREATE INDEX IF NOT EXISTS idx_distribution_delivery_state
                    ON distribution_deliveries(state,lease_until);
                CREATE INDEX IF NOT EXISTS idx_distribution_runs_status_time
                    ON distribution_runs(status,created_at);
                CREATE INDEX IF NOT EXISTS idx_distribution_runs_source_time
                    ON distribution_runs(source_id,created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_distribution_deliveries_run_state
                    ON distribution_deliveries(run_id,state);
                CREATE TABLE IF NOT EXISTS distribution_snapshots (
                    snapshot_id TEXT PRIMARY KEY, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS distribution_acquisitions (
                    run_id TEXT PRIMARY KEY, observed_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS distribution_jev_continuations (
                    id TEXT PRIMARY KEY, state TEXT NOT NULL, lease_until TEXT, claim_token TEXT,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS distribution_delivery_keys (
                    business_key TEXT PRIMARY KEY, delivery_id TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
                    seen_count INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS distribution_observation_sets (
                    run_id TEXT PRIMARY KEY, articles_json TEXT NOT NULL
                );
            """)

    @staticmethod
    def _snapshot(db, value: Any) -> str:
        payload = canonical_json(value)
        identity = sha256_text(payload)
        db.execute("INSERT OR IGNORE INTO distribution_snapshots VALUES(?,?)", (identity, payload))
        return canonical_json({"$snapshot": identity})

    @staticmethod
    def _expand(db, payload: str) -> str:
        value = json.loads(payload)
        if isinstance(value, dict) and "$snapshot" in value:
            row = db.execute("SELECT payload FROM distribution_snapshots WHERE snapshot_id=?",
                             (value["$snapshot"],)).fetchone()
            if row is None:
                raise RuntimeError("distribution_snapshot_missing")
            return row[0]
        return payload

    def _delivery_identity(self, db, run, article_id, binding, revision, admission, reason, now):
        # Poll slots are execution identities, not new business work. Sweep ownership
        # and eligibility transitions (future -> eligible -> expired) remain distinct.
        scope = run["run_id"] if run["mode"] == "CLOSED_SWEEP" else "REALTIME"
        source_json = self._expand(db, run["source_json"])
        eligibility = {k: v for k, v in admission.items() if k != "observed_at"}
        key = sha256_text(canonical_json([scope, article_id, binding, revision,
                                         source_json, eligibility, reason, "classifier:v1"]))
        identity = "delivery-" + key[:32]
        row = db.execute("SELECT delivery_id FROM distribution_delivery_keys WHERE business_key=?",
                         (key,)).fetchone()
        if row:
            db.execute("UPDATE distribution_delivery_keys SET last_seen_at=?,seen_count=seen_count+1 "
                       "WHERE business_key=?", (now, key))
            return row[0]
        if scope == "REALTIME" and reason is None:
            # Preserve successful and in-flight pre-upgrade identities. The state
            # index restricts this lookup to owned work, excluding millions of rejects.
            legacy = db.execute(
                "SELECT d.delivery_id,d.binding_json,d.admission_json,r.source_json "
                "FROM distribution_deliveries d JOIN distribution_runs r USING(run_id) "
                "WHERE d.state IN ('PUBLISHED','WAIT_BODY','PENDING','RUNNING','L2_WAIT') "
                "AND d.article_id=? AND d.ticker=? AND d.terms_revision=? "
                "AND r.mode='REALTIME' ORDER BY d.created_at DESC LIMIT 1",
                (article_id, binding["ticker"], revision)).fetchone()
            if legacy and all((
                json.loads(self._expand(db, legacy["binding_json"])) == binding,
                {k: v for k, v in json.loads(self._expand(db, legacy["admission_json"])).items()
                 if k != "observed_at"} == eligibility,
                json.loads(self._expand(db, legacy["source_json"])) == json.loads(source_json),
            )):
                identity = legacy["delivery_id"]
        db.execute("INSERT INTO distribution_delivery_keys VALUES(?,?,?,?,1)",
                   (key, identity, now, now))
        return identity

    def get_or_create_run(
        self,
        *,
        work_key: str,
        source: SourceDefinition,
        mode: str,
        window_start: datetime | None,
        cutoff: datetime | None,
        roster: list[tuple[TickerSourceBinding, int, dict[str, Any]]],
    ) -> dict[str, Any]:
        run_id = "dist-" + sha256_text(work_key)[:32]
        with self.bus.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO distribution_runs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    run_id,
                    work_key,
                    source.source_id,
                    self._snapshot(db, source.model_dump(mode="json")),
                    mode,
                    window_start.isoformat() if window_start else None,
                    cutoff.isoformat() if cutoff else None,
                    "{}",
                    self._snapshot(db,
                        [
                            {
                                "binding": binding.model_dump(mode="json"),
                                "terms_revision": revision,
                                "admission": admission,
                            }
                            for binding, revision, admission in roster
                        ]
                    ),
                    "PENDING",
                    "UNKNOWN",
                    None,
                    None,
                    utc_now().isoformat(),
                ),
            )
            row = db.execute(
                "SELECT * FROM distribution_runs WHERE work_key=?", (work_key,)
            ).fetchone()
            result = dict(row)
            for field in ("source_json", "roster_json"):
                result[field] = self._expand(db, result[field])
        return result

    def claim_run(self, run_id: str, *, lease_seconds: int = 600) -> str | None:
        now = utc_now()
        token = new_id("claim")
        with self.bus.transaction() as db:
            changed = db.execute(
                "UPDATE distribution_runs SET claim_token=?,lease_until=?,status='RUNNING' "
                "WHERE run_id=? AND status NOT IN ('DONE','PARTIAL','EXPIRED','ABANDONED') "
                "AND (claim_token IS NULL OR lease_until<=?)",
                (
                    token,
                    (now + timedelta(seconds=lease_seconds)).isoformat(),
                    run_id,
                    now.isoformat(),
                ),
            ).rowcount
        return token if changed else None

    def run(self, run_id: str) -> dict[str, Any] | None:
        with self.bus._connect() as db:
            row = db.execute("SELECT * FROM distribution_runs WHERE run_id=?", (run_id,)).fetchone()
            if row:
                result = dict(row)
                for field in ("source_json", "roster_json"):
                    result[field] = self._expand(db, result[field])
                return result
        return None

    def release_run(self, run_id: str, token: str) -> None:
        with self.bus.transaction() as db:
            db.execute(
                "UPDATE distribution_runs SET claim_token=NULL,lease_until=NULL,status='PENDING' "
                "WHERE run_id=? AND claim_token=?",
                (run_id, token),
            )

    def attach_target(
        self, run_id: str, binding: TickerSourceBinding, revision: int, admission: dict[str, Any]
    ) -> None:
        """A later sweep owner may reuse the run while retaining its own admission context."""
        with self.bus.transaction() as db:
            run = db.execute(
                "SELECT * FROM distribution_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if run is None:
                raise ValueError(f"distribution run not found: {run_id}")
            roster = json.loads(self._expand(db, run["roster_json"]))
            if not any(item["binding"]["ticker"] == binding.ticker for item in roster):
                roster.append(
                    {
                        "binding": binding.model_dump(mode="json"),
                        "terms_revision": revision,
                        "admission": admission,
                    }
                )
                db.execute(
                    "UPDATE distribution_runs SET roster_json=? WHERE run_id=?",
                    (self._snapshot(db, roster), run_id),
                )
            articles = db.execute(
                "SELECT o.article_id,a.body_state,a.original_json FROM distribution_observations o "
                "JOIN distribution_articles a USING(article_id) WHERE o.run_id=?",
                (run_id,),
            ).fetchall()
            membership = db.execute("SELECT articles_json FROM distribution_observation_sets WHERE run_id=?",
                                    (run_id,)).fetchone()
            if membership:
                identities = json.loads(self._expand(db, membership[0]))
                articles = [db.execute("SELECT article_id,body_state,original_json FROM distribution_articles "
                                       "WHERE article_id=?", (identity,)).fetchone()
                            for identity in identities]
            for article in articles:
                article_id = article["article_id"]
                state = _delivery_state(article["body_state"])
                original = RawMessageInput.model_validate_json(article["original_json"])
                reason = _admission_reason(original, admission)
                if reason:
                    state = "ADMISSION_REJECTED"
                delivery_id = self._delivery_identity(
                    db, run, article_id, binding.model_dump(mode="json"), revision,
                    admission, reason, utc_now().isoformat())
                db.execute(
                    "INSERT OR IGNORE INTO distribution_deliveries "
                    "(delivery_id,run_id,article_id,ticker,binding_json,"
                    "terms_revision,admission_json,state,result_json,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        delivery_id,
                        run_id,
                        article_id,
                        binding.ticker,
                        self._snapshot(db, binding.model_dump(mode="json")),
                        revision,
                        self._snapshot(db, admission),
                        state,
                        canonical_json({"reason": reason}) if reason else None,
                        utc_now().isoformat(),
                    ),
                )

    def ingest(
        self,
        run_id: str,
        token: str,
        source: SourceDefinition,
        messages: list[RawMessageInput],
        *,
        checkpoint: dict[str, Any],
        coverage: str,
        done: bool,
        deadline_seconds: int,
        pipeline_version: str | None,
    ) -> list[str]:
        """Upsert observations and jobs before advancing the run checkpoint."""
        row = self.run(run_id)
        if row is None or row["claim_token"] != token:
            raise RuntimeError("distribution_run_lease_lost")
        identities = None
        if row["mode"] == "REALTIME":
            with self.bus._connect() as db:
                prior = db.execute(
                    "SELECT articles_json FROM distribution_observation_sets WHERE run_id=?", (run_id,)
                ).fetchone()
                identities = set(json.loads(self._expand(db, prior[0]))) if prior else set()
        job_ids: list[str] = []
        for message in messages:
            article_key = sha256_text(
                canonical_json([source.source_id, message.external_id or message.url])
            )
            input_version = sha256_text(
                canonical_json(
                    [
                        message.title,
                        message.summary,
                        message.body,
                        message.url,
                        message.published_at.isoformat()
                        if message.publication_time_basis != "UNKNOWN_FIRST_SEEN" else None,
                        message.publication_time_basis,
                        message.raw_payload.get("updated_at")
                        if isinstance(message.raw_payload, dict)
                        else None,
                    ]
                )
            )
            legacy_version = sha256_text(canonical_json([
                message.title, message.summary, message.body, message.url,
                message.raw_payload.get("updated_at") if isinstance(message.raw_payload, dict) else None,
            ]))
            with self.bus._connect() as db:
                legacy = db.execute("SELECT input_version,original_json FROM distribution_articles "
                                    "WHERE article_key=? AND input_version=?",
                                    (article_key, legacy_version)).fetchone()
            if legacy:
                previous = RawMessageInput.model_validate_json(legacy["original_json"])
                if (previous.publication_time_basis == message.publication_time_basis
                        and (previous.published_at == message.published_at
                             or message.publication_time_basis == "UNKNOWN_FIRST_SEEN")):
                    input_version = legacy["input_version"]
            article_id = "article-" + sha256_text(article_key + input_version)[:32]
            now = utc_now().isoformat()
            with self.bus.transaction() as db:
                active_run = db.execute(
                    "SELECT * FROM distribution_runs WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                if active_run is None or active_run["claim_token"] != token:
                    raise RuntimeError("distribution_run_lease_lost")
                roster = json.loads(self._expand(db, active_run["roster_json"]))
                db.execute(
                    "INSERT OR IGNORE INTO distribution_articles VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        article_id,
                        article_key,
                        input_version,
                        source.source_id,
                        canonical_json(message.model_dump(mode="json")),
                        None,
                        None,
                        "WAIT_BODY",
                        now,
                        now,
                    ),
                )
                db.execute(
                    "UPDATE distribution_articles SET last_seen_at=? WHERE article_id=?",
                    (now, article_id),
                )
                article = db.execute(
                    "SELECT body_state,original_json FROM distribution_articles WHERE article_id=?",
                    (article_id,),
                ).fetchone()
                delivery_state = _delivery_state(article[0])
                original = RawMessageInput.model_validate_json(article["original_json"])
                new_work = False
                needs_body = False
                for target in roster:
                    binding = target["binding"]
                    ticker = binding["ticker"]
                    reason = _admission_reason(original, target["admission"])
                    needs_body = needs_body or reason is None
                    delivery_id = self._delivery_identity(
                        db, active_run, article_id, binding, target["terms_revision"],
                        target["admission"], reason, now)
                    inserted = db.execute(
                        "INSERT OR IGNORE INTO distribution_deliveries "
                        "(delivery_id,run_id,article_id,ticker,binding_json,"
                        "terms_revision,admission_json,state,result_json,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (
                            delivery_id,
                            run_id,
                            article_id,
                            ticker,
                            self._snapshot(db, binding),
                            target["terms_revision"],
                            self._snapshot(db, target["admission"]),
                            "ADMISSION_REJECTED" if reason else delivery_state,
                            canonical_json({"reason": reason}) if reason else None,
                            now,
                        ),
                    ).rowcount
                    new_work = new_work or bool(inserted)
                if new_work or active_run["mode"] == "CLOSED_SWEEP":
                    db.execute("INSERT OR IGNORE INTO distribution_observations VALUES(?,?,?)",
                               (run_id, article_id, now))
                if identities is not None:
                    identities.add(article_id)
            with self.bus._connect() as db:
                article = db.execute(
                    "SELECT body_state FROM distribution_articles WHERE article_id=?", (article_id,)
                ).fetchone()
            if needs_body and article and article[0] == "WAIT_BODY":
                with self.bus.atomic_intake():
                    from .body_results import ArticleBodyResults

                    message = message.model_copy(update={"metadata":{**message.metadata,"body_observation_source_id":source.source_id}})
                    body_result, work_kind = ArticleBodyResults(self.bus).schedule(message, source.source_id)
                    message = message.model_copy(update={"metadata":{**message.metadata,
                        "article_body_result_key":body_result["fetch_key"]}})
                    from .schema import identity_key_for
                    for target in roster:
                        if _admission_reason(message,target["admission"]) is None:
                            self.bus.observe_input(message,ticker=target["binding"]["ticker"],
                                source_id=source.source_id,identity_key=identity_key_for(source.source_id,message),now=utc_now())
                    intake_key = sha256_text(canonical_json(["distribution", article_id]))
                    task_at=utc_now()
                    job = EnrichmentJob(
                        job_id="enrich-" + intake_key,
                        intake_key=intake_key,
                        poll_run_id=run_id,
                        source=source,
                        binding=None,
                        owner_kind="distribution_article",
                        article_id=article_id,
                        message=message,
                        first_task_at=task_at,
                        created_at=task_at,
                        deadline_at=task_at + timedelta(seconds=180),
                        fetch_budget_seconds=90,
                        pipeline_version=pipeline_version,
                        body_result_key=body_result["fetch_key"],
                        work_kind="new_article" if work_kind == "reuse" else work_kind,
                    )
                    self.bus.enqueue_enrichment_job(job)
                    job_ids.append(job.job_id)
        with self.bus.transaction() as db:
            changed = db.execute(
                "UPDATE distribution_runs SET checkpoint_json=?,coverage=?,status=?,"
                "claim_token=NULL,lease_until=NULL "
                "WHERE run_id=? AND claim_token=?",
                (
                    canonical_json(checkpoint),
                    coverage,
                    "DONE" if done else "PENDING",
                    run_id,
                    token,
                ),
            ).rowcount
            if not changed:
                raise RuntimeError("distribution_run_lease_lost")
            if identities is not None:
                db.execute(
                    "INSERT INTO distribution_observation_sets VALUES(?,?) "
                    "ON CONFLICT(run_id) DO UPDATE SET articles_json=excluded.articles_json",
                    (run_id, self._snapshot(db, sorted(identities))),
                )
        return job_ids

    def finalize_article(
        self,
        job: EnrichmentJob,
        message: RawMessageInput,
        outcome_payload: dict[str, Any] | None,
    ) -> None:
        assert job.article_id
        message = message.model_copy(update={'metadata': {**message.metadata,
            'pipeline_trace': {**message.metadata.get('pipeline_trace', {}),
                               'body_ready_at': utc_now().isoformat()}}})
        content_version = sha256_text(
            canonical_json(
                [
                    message.title,
                    message.summary,
                    message.body,
                    message.metadata.get("media_enrichment", {}).get("outcome"),
                ]
            )
        )
        valid = bool((message.title or "").strip() or (message.summary or "").strip())
        current_source = self.bus.get_source(job.source.source_id)
        complete_body_required = _complete_body_required(current_source or job.source)
        state = (
            "NO_PUBLIC_BODY"
            if complete_body_required and not _complete_body_verified(message)
            else "READY"
            if valid
            else "EMPTY_CONTENT"
        )
        with self.bus.transaction() as db:
            if job.claim_token:
                self.bus._assert_enrichment_claim(db, job.job_id, job.claim_token)
            db.execute(
                "UPDATE distribution_articles SET enriched_json=?,content_version=?,"
                "body_state=? WHERE article_id=?",
                (
                    canonical_json(message.model_dump(mode="json")),
                    content_version,
                    state,
                    job.article_id,
                ),
            )
            db.execute(
                "UPDATE distribution_deliveries SET state=? WHERE article_id=? "
                "AND state='WAIT_BODY'",
                ("PENDING" if state == "READY" else state, job.article_id),
            )
            if outcome_payload and outcome_payload.get("payload", {}).get("site_outcome", True) and not outcome_payload.get("payload", {}).get("cache_reused"):
                now = utc_now().isoformat()
                db.execute(
                    "INSERT OR IGNORE INTO site_strategy_result_outbox "
                    "(outbox_id,kind,status,attempts,next_attempt_at,created_at,payload_json) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (job.execution_id, "body", "PENDING", 0, now, now, canonical_json(outcome_payload)),
                )
            self.bus._finish_enrichment(db, job.job_id, outcome_payload)

    def defer_decisions(self, payload):
        identity = payload["id"]
        with self.bus.transaction() as db:
            db.execute(
                "INSERT OR IGNORE INTO distribution_jev_continuations VALUES(?,'PENDING',NULL,NULL,?)",
                (identity, payload["encoded"]),
            )
            for row in payload["rows"]:
                if not payload["relevant"].get(row["ticker"]):
                    db.execute(
                        "UPDATE distribution_deliveries SET state='L2_WAIT' WHERE delivery_id=? AND claim_token=?",
                        (row["delivery_id"], row["claim_token"]),
                    )

    def claim_decisions(self, limit):
        now = utc_now()
        with self.bus.transaction() as db:
            rows = db.execute(
                "SELECT id,payload AS encoded FROM distribution_jev_continuations "
                "WHERE state='PENDING' OR (state='RUNNING' AND lease_until<?) ORDER BY rowid LIMIT ?",
                (now.isoformat(), limit),
            ).fetchall()
            result = []
            for row in rows:
                token = new_id("decision-lease")
                db.execute(
                    "UPDATE distribution_jev_continuations SET state='RUNNING',lease_until=?,claim_token=? WHERE id=?",
                    ((now + timedelta(seconds=90)).isoformat(), token, row["id"]),
                )
                result.append((row["id"], token, row["encoded"]))
        return result

    def ready_work(self):
        now = utc_now().isoformat()
        with self.bus._connect() as db:
            deliveries = db.execute("SELECT 1 FROM distribution_deliveries WHERE "
                "(state='PENDING' AND (lease_until IS NULL OR lease_until<=?)) "
                "OR (state='RUNNING' AND lease_until<=?) LIMIT 1", (now,now)).fetchone()
            decisions = db.execute("SELECT 1 FROM distribution_jev_continuations WHERE state='PENDING' "
                "OR (state='RUNNING' AND lease_until<=?) LIMIT 1", (now,)).fetchone()
        return bool(deliveries), bool(decisions)

    def next_work_at(self):
        with self.bus._connect() as db:
            row = db.execute("SELECT min(at) FROM (SELECT min(coalesce(d.lease_until,?)) at FROM distribution_deliveries d "
                "JOIN distribution_runs r USING(run_id) WHERE r.status NOT IN ('EXPIRED','ABANDONED') "
                "AND d.state IN ('PENDING','RUNNING') UNION ALL "
                "SELECT min(CASE WHEN state='PENDING' THEN ? ELSE lease_until END) FROM distribution_jev_continuations "
                "WHERE state IN ('PENDING','RUNNING'))", (utc_now().isoformat(), utc_now().isoformat())).fetchone()
        return row[0] if row else None

    def finish_decisions(self, identity, token):
        with self.bus.transaction() as db:
            db.execute(
                "DELETE FROM distribution_jev_continuations WHERE id=? AND claim_token=?",
                (identity, token),
            )

    def resume_decisions(self, identity, token, rows):
        """Recover only unfinished deliveries; payload tokens are never reusable leases."""
        with self.bus.transaction() as db:
            owner = db.execute(
                "SELECT 1 FROM distribution_jev_continuations WHERE id=? AND claim_token=?",
                (identity, token),
            ).fetchone()
            if not owner:
                raise RuntimeError("distribution_continuation_lease_lost")
            pending = []
            for row in rows:
                live = db.execute(
                    "SELECT state FROM distribution_deliveries WHERE delivery_id=?",
                    (row["delivery_id"],),
                ).fetchone()
                if not live or live[0] != "L2_WAIT":
                    continue
                fresh = new_id("decision-delivery")
                db.execute(
                    "UPDATE distribution_deliveries SET claim_token=?,lease_until=? "
                    "WHERE delivery_id=? AND state='L2_WAIT'",
                    (fresh, (utc_now()+timedelta(seconds=90)).isoformat(), row["delivery_id"]),
                )
                pending.append({**row, "claim_token": fresh})
            return pending

    def renew_decisions(self, identity, token, rows):
        with self.bus.transaction() as db:
            until = (utc_now()+timedelta(seconds=90)).isoformat()
            changed = db.execute(
                "UPDATE distribution_jev_continuations SET lease_until=? WHERE id=? AND claim_token=?",
                (until, identity, token),
            ).rowcount
            if not changed:
                raise RuntimeError("distribution_continuation_lease_lost")
            db.executemany(
                "UPDATE distribution_deliveries SET lease_until=? WHERE delivery_id=? AND claim_token=?",
                [(until, row["delivery_id"], row["claim_token"]) for row in rows],
            )

    def cached_decisions(self, rows):
        with self.bus._connect() as db:
            result = {}
            for row in rows:
                value = db.execute(
                    "SELECT * FROM distribution_decisions WHERE article_id=? AND content_version=? "
                    "AND ticker=? AND terms_revision=? AND classifier_version='v1' AND error_code IS NULL",
                    (row["article_id"], row["content_version"], row["ticker"], row["terms_revision"]),
                ).fetchone()
                if value:
                    result[row["ticker"]] = dict(value)
            return result

    def claim_deliveries(self, *, limit: int = 16, article_limit: int | None = None) -> list[dict[str, Any]]:
        now = utc_now()
        with self.bus.transaction() as db:
            db.execute(
                "UPDATE distribution_deliveries SET state='FAILED',claim_token=NULL,"
                "lease_until=NULL,"
                "result_json=? WHERE state='RUNNING' AND lease_until<=? AND attempts>=3",
                (canonical_json({"reason": "DELIVERY_RETRY_EXHAUSTED"}), now.isoformat()),
            )
            group_filter = ""
            params = [now.isoformat(),now.isoformat()]
            if article_limit is not None:
                group_filter = (
                    "AND (d.article_id,d.terms_revision) IN ("
                    "SELECT d2.article_id,d2.terms_revision FROM distribution_deliveries d2 "
                    "JOIN distribution_runs r2 USING(run_id) "
                    "WHERE r2.status NOT IN ('EXPIRED','ABANDONED') AND "
                    "((d2.state='PENDING' AND (d2.lease_until IS NULL OR d2.lease_until<=?)) OR (d2.state='RUNNING' AND d2.lease_until<=?)) "
                    "GROUP BY d2.article_id,d2.terms_revision ORDER BY min(d2.created_at) LIMIT ?) "
                )
                params.extend([now.isoformat(),now.isoformat(), article_limit])
            params.append(1000 if article_limit is not None else limit)
            rows = db.execute(
                "SELECT d.*,a.enriched_json,a.original_json,a.content_version,r.source_json "
                "FROM distribution_deliveries d JOIN distribution_articles a USING(article_id) "
                "JOIN distribution_runs r USING(run_id) "
                "WHERE r.status NOT IN ('EXPIRED','ABANDONED') AND "
                "((d.state='PENDING' AND (d.lease_until IS NULL OR d.lease_until<=?)) OR (d.state='RUNNING' AND d.lease_until<=?)) "
                + group_filter + "ORDER BY d.created_at LIMIT ?",
                params,
            ).fetchall()
            claimed = []
            for row in rows:
                token = new_id("claim")
                db.execute(
                    "UPDATE distribution_deliveries SET state='RUNNING',claim_token=?,"
                    "lease_until=?,attempts=attempts+1 WHERE delivery_id=?",
                    (token, (now + timedelta(seconds=90)).isoformat(), row["delivery_id"]),
                )
                result = {**dict(row), "claim_token": token}
                for field in ("binding_json", "admission_json", "source_json"):
                    result[field] = self._expand(db, result[field])
                claimed.append(result)
        return claimed

    def expire_runs(self, *, limit: int = 200) -> int:
        """Retain audit rows; never retire an owned claim or a durable closed sweep."""
        now = utc_now()
        # Three days also covers DATE/UNKNOWN inputs' today+yesterday admission.
        before = (now - timedelta(days=3)).isoformat()
        count = 0
        prepared = []
        with self.bus._connect() as db:
            runs = db.execute(
                "SELECT run_id,checkpoint_json FROM distribution_runs "
                "WHERE status IN ('PENDING','RUNNING') AND mode='REALTIME' "
                "AND created_at<? AND (claim_token IS NULL OR lease_until<=?) "
                "ORDER BY created_at LIMIT ?",
                (before, now.isoformat(), limit),
            ).fetchall()
            for run in runs:
                pending = db.execute(
                    "SELECT d.delivery_id,d.state,d.lease_until,d.admission_json,a.original_json "
                    "FROM distribution_deliveries d JOIN distribution_articles a USING(article_id) "
                    "WHERE d.run_id=? AND d.state IN ('WAIT_BODY','PENDING','RUNNING','L2_WAIT')",
                    (run["run_id"],),
                ).fetchall()
                expired = []
                for row in pending:
                    if (
                        row["state"] == "RUNNING"
                        and row["lease_until"]
                        and datetime.fromisoformat(row["lease_until"]) > now
                    ):
                        break
                    admission = AdmissionContext.model_validate_json(self._expand(db, row["admission_json"]))
                    message = RawMessageInput.model_validate_json(row["original_json"])
                    if (
                        admission.mode != "REALTIME"
                        or evaluate_admission(
                            message.published_at, admission, now, message.publication_time_basis
                        )
                        is None
                    ):
                        break
                    expired.append(row["delivery_id"])
                else:
                    audit = {
                        **json.loads(run["checkpoint_json"]),
                        "retired_at": now.isoformat(),
                        "retirement_reason": "ORIGINAL_REALTIME_WINDOW_EXPIRED",
                    }
                    prepared.append((run["run_id"], canonical_json(audit), expired))
        for run_id, audit, expired in prepared:
            with self.bus.transaction() as db:
                changed = db.execute(
                    "UPDATE distribution_runs SET status='EXPIRED',claim_token=NULL,"
                    "lease_until=NULL,checkpoint_json=? WHERE run_id=? AND mode='REALTIME' "
                    "AND status IN ('PENDING','RUNNING') AND (claim_token IS NULL OR lease_until<=?)",
                    (audit,run_id,now.isoformat())).rowcount
                if not changed:
                    continue
                for delivery_id in expired:
                    db.execute("UPDATE distribution_deliveries SET state='EXPIRED',claim_token=NULL,"
                        "lease_until=NULL,result_json=? WHERE delivery_id=? "
                        "AND (claim_token IS NULL OR lease_until<=?)",
                        (canonical_json({"reason":"ORIGINAL_REALTIME_WINDOW_EXPIRED"}),
                         delivery_id,now.isoformat()))
                count += 1

        return count

    def finish_delivery(
        self, delivery_id: str, claim_token: str, state: str, result: dict[str, Any]
    ) -> None:
        with self.bus.transaction() as db:
            changed = db.execute(
                "UPDATE distribution_deliveries SET state=?,result_json=?,"
                "claim_token=NULL,lease_until=NULL "
                "WHERE delivery_id=? AND claim_token=?",
                (state, canonical_json(result), delivery_id, claim_token),
            ).rowcount
            if not changed:
                raise RuntimeError("distribution_delivery_lease_lost")

    def settle_delivery(self, bus, row, source, message, *, regex_result,
                        jev_result, jev_attempts, error_code):
        """One fenced business commit, including decision and publication receipt."""
        from .schema import TickerMonitoringStatus
        with self.bus.atomic_intake() as db:
            live = db.execute('SELECT d.claim_token,d.state,a.content_version '
                'FROM distribution_deliveries d JOIN distribution_articles a USING(article_id) '
                'WHERE d.delivery_id=?', (row['delivery_id'],)).fetchone()
            if not live or live['claim_token'] != row['claim_token']:
                return None
            if live['content_version'] != row['content_version']:
                self.finish_delivery(row['delivery_id'],row['claim_token'],'PENDING',
                                     {'reason':'CONTENT_VERSION_CHANGED'})
                return None
            relevant = regex_result or (jev_result is not None and jev_result >= .5)
            unresolved = not relevant and jev_result is None and bool(error_code)
            decision = self.record_decision(row,regex_result=regex_result,jev_result=jev_result,
                jev_attempts=jev_attempts,error_code=error_code,
                final_result='ERROR' if unresolved else 'RELEVANT' if relevant else 'NOT_RELEVANT')
            if unresolved:
                terminal = error_code == 'JEV_INPUT_LIMIT'
                self.finish_delivery(row['delivery_id'],row['claim_token'],
                    'FAILED' if terminal else 'PENDING',{'decision_id':decision,'reason':error_code})
                if not terminal:
                    # Reuse the existing pending lease clock as a not-before.
                    # Release the continuation slot; a provider outage is not a
                    # permanent negative relevance decision or a tight retry loop.
                    db.execute('UPDATE distribution_deliveries SET lease_until=? WHERE delivery_id=?',
                        ((utc_now()+timedelta(seconds=60)).isoformat(),row['delivery_id']))
                return None
            if not relevant:
                self.finish_delivery(row['delivery_id'],row['claim_token'],'NOT_RELEVANT',
                                     {'decision_id':decision,'reason':error_code})
                return None
            snapshot = TickerSourceBinding.model_validate_json(row['binding_json'])
            binding = self.bus.get_binding(snapshot.binding_id)
            ticker = self.bus.get_ticker_state(snapshot.ticker)
            current_source = self.bus.get_source(source.source_id)
            if (not binding or not binding.enabled or binding.tombstoned_at
                    or not current_source or not current_source.enabled or not ticker
                    or ticker.status != TickerMonitoringStatus.RUNNING):
                self.finish_delivery(row['delivery_id'],row['claim_token'],'CANCELLED',{'decision_id':decision})
                return None
            context = AdmissionContext.model_validate_json(row['admission_json'])
            reason = evaluate_admission(message.published_at,context,utc_now(),message.publication_time_basis)
            known=self.bus.known_published_article(binding,message)
            if reason and not known:
                self.finish_delivery(row['delivery_id'],row['claim_token'],'ADMISSION_REJECTED',
                                     {'decision_id':decision,'reason':reason})
                return None
            enriched = message.model_copy(update={'admission_context':context,'metadata':{
                **message.metadata, 'distribution': {'decision_id':decision,
                'terms_revision':row['terms_revision'],'regex_hit':regex_result,'jev_result':jev_result},
                'pipeline_trace': {**message.metadata.get('pipeline_trace',{}),
                                   'decision_ready_at':message.metadata.get('pipeline_trace',{}).get(
                                       'decision_ready_at') or utc_now().isoformat()}}})
            result = bus._accept_message(source=current_source,binding=binding,message=enriched,
                bootstrap=False,trusted_enrichment=True,
                enrichment_input=RawMessageInput.model_validate_json(row['original_json']),
                known_article_raw_id=known.raw_message_id if known else None)
            state = ('DEDUPLICATED' if result.decision.value=='duplicate' else
                     'ADMISSION_REJECTED' if result.decision.value=='filtered' else 'PUBLISHED')
            self.finish_delivery(row['delivery_id'],row['claim_token'],state,
                                 {'decision_id':decision,'ingest':result.model_dump(mode='json')})
            return result, enriched

    def record_decision(
        self,
        row: dict[str, Any],
        *,
        regex_result: bool,
        jev_result: float | None,
        jev_attempts: int,
        error_code: str | None,
        final_result: str,
    ) -> str:
        decision_id = (
            "decision-"
            + sha256_text(
                canonical_json(
                    [
                        row["article_id"],
                        row["content_version"],
                        row["ticker"],
                        row["terms_revision"],
                        "v1",
                    ]
                )
            )[:32]
        )
        with self.bus.transaction() as db:
            db.execute(
                "INSERT INTO distribution_decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(decision_id) DO UPDATE SET regex_result=excluded.regex_result,"
                "jev_result=excluded.jev_result,jev_attempts=excluded.jev_attempts,"
                "error_code=excluded.error_code,final_result=excluded.final_result,created_at=excluded.created_at "
                "WHERE distribution_decisions.error_code IS NOT NULL",
                (
                    decision_id,
                    row["article_id"],
                    row["content_version"],
                    row["ticker"],
                    row["terms_revision"],
                    "v1",
                    int(regex_result),
                    jev_result,
                    jev_attempts,
                    error_code,
                    final_result,
                    utc_now().isoformat(),
                ),
            )
        return decision_id

    def update_jev_decision(
        self,
        row: dict[str, Any],
        value: float | None,
        attempts: int,
        error_code: str | None,
    ) -> None:
        with self.bus.transaction() as db:
            db.execute(
                "UPDATE distribution_decisions SET jev_result=?,jev_attempts=?,error_code=? "
                "WHERE article_id=? AND content_version=? AND ticker=? "
                "AND terms_revision=? AND classifier_version='v1'",
                (
                    value,
                    attempts,
                    error_code,
                    row["article_id"],
                    row["content_version"],
                    row["ticker"],
                    row["terms_revision"],
                ),
            )

    def pending_for_run(self, run_id: str, ticker: str) -> list[str]:
        with self.bus._connect() as db:
            rows = db.execute(
                "SELECT delivery_id FROM distribution_deliveries WHERE run_id=? AND ticker=? "
                "AND state IN ('WAIT_BODY','PENDING','RUNNING','L2_WAIT')",
                (run_id, ticker),
            ).fetchall()
            continuations=[r[0] for r in db.execute("SELECT json_extract(result_json,'$.continuation_id') "
                "FROM distribution_deliveries WHERE run_id=? AND ticker=? "
                "AND json_extract(result_json,'$.continuation_id') IS NOT NULL",(run_id,ticker))]
        from .live_repository import LiveRepository
        return [row[0] for row in rows]+LiveRepository(self.bus).pending_ids(continuations)

    def failures_for_run(self, run_id: str, ticker: str) -> list[str]:
        with self.bus._connect() as db:
            rows = db.execute(
                "SELECT delivery_id FROM distribution_deliveries WHERE run_id=? AND ticker=? "
                "AND state IN ('FAILED','CONFIG_INCOMPLETE','EMPTY_CONTENT')",
                (run_id, ticker),
            ).fetchall()
            continuations=[r[0] for r in db.execute("SELECT json_extract(result_json,'$.continuation_id') "
                "FROM distribution_deliveries WHERE run_id=? AND ticker=? "
                "AND json_extract(result_json,'$.continuation_id') IS NOT NULL",(run_id,ticker))]
        from .live_repository import LiveRepository
        return [row[0] for row in rows]+LiveRepository(self.bus).failures_for_work(continuations)

    def status(self, source_id: str) -> list[dict[str, Any]]:
        with self.bus._connect() as db:
            rows = db.execute(
                "SELECT run_id,mode,status,coverage,created_at FROM distribution_runs "
                "WHERE source_id=? ORDER BY created_at DESC LIMIT 20",
                (source_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def summary(self, source_id: str) -> dict[str, Any]:
        with self.bus._connect() as db:
            articles = db.execute(
                "SELECT body_state,COUNT(*) AS count FROM distribution_articles "
                "WHERE source_id=? GROUP BY body_state",
                (source_id,),
            ).fetchall()
            deliveries = db.execute(
                "SELECT d.state,COUNT(*) AS count FROM distribution_deliveries d "
                "JOIN distribution_runs r USING(run_id) WHERE r.source_id=? "
                "GROUP BY d.state",
                (source_id,),
            ).fetchall()
            decisions = db.execute(
                "SELECT COUNT(*) AS total,"
                "SUM(CASE WHEN regex_result=1 THEN 1 ELSE 0 END) AS regex_hits,"
                "SUM(CASE WHEN jev_result>=0.5 THEN 1 ELSE 0 END) AS jev_hits,"
                "SUM(CASE WHEN error_code IS NOT NULL THEN 1 ELSE 0 END) AS jev_errors "
                "FROM distribution_decisions x "
                "JOIN distribution_articles a USING(article_id) WHERE a.source_id=?",
                (source_id,),
            ).fetchone()
        return {
            "source_id": source_id,
            "body_states": {row["body_state"]: row["count"] for row in articles},
            "delivery_states": {row["state"]: row["count"] for row in deliveries},
            "classifier": {
                key: int(decisions[key] or 0)
                for key in ("total", "regex_hits", "jev_hits", "jev_errors")
            },
        }

    def decisions(self, ticker: str, *, limit: int = 50) -> list[dict[str, Any]]:
        with self.bus._connect() as db:
            rows = db.execute(
                "SELECT * FROM distribution_decisions WHERE ticker=? "
                "ORDER BY created_at DESC LIMIT ?",
                (ticker.upper(), max(1, min(limit, 500))),
            ).fetchall()
        return [dict(row) for row in rows]
