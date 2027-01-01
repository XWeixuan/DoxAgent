"""Realtime article work and ticker decisions without poll-run relays."""

from __future__ import annotations

import asyncio
import logging
import json
import time
from collections import defaultdict, Counter
from datetime import datetime, timedelta
from pathlib import Path

from doxagent.content_enrichment.schema import EnrichmentJob
from doxagent.content_enrichment.bloomberg import verified_subscription_result
from .body_results import ArticleBodyResults, RELEASE_SOURCES, verified_release
from .live_repository import LiveRepository
from .monitoring_terms import MonitoringTermsService
from .relevance import PreparedText, regex_relevant
from .test_delivery import resolve_binding
from .schema import AcquisitionMode, RawMessageInput, utc_now

log = logging.getLogger(__name__)


def decision_model_deadline(row, source):
    if source.acquisition_mode is not AcquisitionMode.BY_DISTRIBUTION:
        return None
    # Article discovery also survives source takeovers/canonical merges; neither
    # retries nor a later BODY revision opens another model window.
    discovered = min(
        datetime.fromisoformat(at)
        for at in (row['first_seen_at'], row.get('first_discovered_at')) if at
    )
    return discovered + timedelta(minutes=10)


class LiveQueue:
    def __init__(self, bus):
        self.bus = bus
        self.repository = LiveRepository(bus.repository)
        self._sources = {}
        self._claim_round = 0
        self.active_claims = set()
        self._spool_replay_at = float("-inf")
        self._maintenance_at = 0
    def enqueue_compatibility_input(self, job):
        """Current direct Binding ingress uses the same article/target core.

        Frozen distribution rows continue through their original finite commit
        contract, rather than being translated into current target configuration.
        """
        if job.binding is None:
            raise ValueError('Direct ingress requires its existing Binding')
        prepared=self.repository.prepare_input(job.source,
            [(job.binding.binding_id,job.binding.ticker,0)],[job.message],
            observed_at=job.created_at.isoformat(),unit='compatibility',bootstrap=job.bootstrap,
            admission=job.message.admission_context)
        keys=self.repository.accept(prepared)
        if not keys:
            return None,False
        key=keys[0].removeprefix('live:')
        current=self.repository.get(key)
        task_at=datetime.fromisoformat(current.get('first_task_at') or current.get('ready_since') or (job.first_task_at or job.created_at).isoformat())
        return job.model_copy(update={'job_id':'live:'+key,'article_id':key,'owner_kind':'live_article','first_task_at':task_at,'deadline_at':task_at+timedelta(seconds=180),'fetch_budget_seconds':90,
            'result':{'continuation_id':'live:'+key}}),True

    def source(self, identity):
        with self.bus.repository._connect() as db:
            row = db.execute(
                "SELECT version,enabled FROM source_definitions WHERE source_id=?", (identity,)
            ).fetchone()
        if not row or not row[1]:
            return None
        cached = self._sources.get(identity)
        if cached and cached.version == row[0]:
            return cached
        source = self.bus.repository.get_source(identity)
        self._sources[identity] = source
        return source

    async def _claim(self, *, limit, background=False):
        candidates = await self.bus.storage.read(self.bus.repository.bus_read_only, self.repository.claim_candidates, limit=limit, background=background)
        if not candidates:
            return []
        return await self.bus.storage.call(self.repository.claim, limit=limit, background=background, candidates=candidates)

    async def claim(self, limit, *, allow_background=True):
        if time.monotonic() - self._spool_replay_at >= 5:
            self._spool_replay_at = time.monotonic()
            pending = await self.bus.storage.prepare(self.repository.pending_spool, None)
            for value in pending:
                if (value["key"], str(value["input_revision"]), value["token"]) in self.active_claims:
                    continue
                current = await self.bus.storage.read(self.bus.repository.bus_read_only, self.repository.get, value["key"])
                if (
                    not current
                    or str(current["input_revision"]) != str(value["input_revision"])
                    or current.get("last_result_id") == value["result_id"]
                ):
                    await asyncio.to_thread(Path(value["spool_path"]).unlink, missing_ok=True)
                elif current.get("claim_token") == value["token"]:
                    await self.bus.storage.call(
                        self.repository.commit_result, value, _lane_priority=0
                    )
                    await asyncio.to_thread(Path(value["spool_path"]).unlink, missing_ok=True)
        if limit <= 0:
            return []
        claims = await self._claim(limit=min(limit, 8))
        jobs = await asyncio.gather(*(self.materialize(claim) for claim in claims))
        return [job for job in jobs if job is not None]

    async def materialize(self, claim):
        key, revision, token = claim
        # Prefer a previously successful download to any new HTTP work.
        resumed = False
        pending = await self.bus.storage.prepare(self.repository.pending_spool, key)
        for value in pending:
            current = await self.bus.storage.read(self.bus.repository.bus_read_only, self.repository.get, key)
            if current.get("last_result_id") == value["result_id"]:
                await asyncio.to_thread(Path(value["spool_path"]).unlink, missing_ok=True)
                continue
            if str(value["input_revision"]) == str(revision):
                await self.bus.storage.call(
                    self.repository.commit_result, value, token=token, _lane_priority=0
                )
                resumed = True
            await asyncio.to_thread(Path(value["spool_path"]).unlink, missing_ok=True)
        if resumed:
            return None
        job = await self.bus.storage.prepare(self._job, key, revision, token)
        if job:
            cached = job.result.get("live_cached") or {}
            observed = cached.get("first_observed_at")
            if observed and datetime.fromisoformat(observed) < job.created_at:
                await self.bus.storage.call(self.repository.adopt_first_seen, key, observed)
                job = job.model_copy(
                    update={
                        "created_at": datetime.fromisoformat(observed),
                        "message": job.message.model_copy(
                            update={"published_at": datetime.fromisoformat(observed)}
                        )
                        if job.message.publication_time_basis == "UNKNOWN_FIRST_SEEN"
                        else job.message,
                    }
                )
        return job
    def _job(self, key, revision, token):
        with self.bus.repository.connection_scope(readonly=True):
            return self._materialize_job(key, revision, token)

    def _materialize_job(self, key, revision, token):
        row = self.repository.get(key)
        if not row or str(row["input_revision"]) != str(revision) or row.get("claim_token") != token:
            return None
        source = self.source(row["source_id"])
        if source is None:
            # Already captured input is allowed to finish after source disable.
            source = self.bus.repository.get_source(row["source_id"])
        if source is None:
            return None
        source = source.model_copy(update={"delivery_mode": row.get("delivery_mode", "production")})
        message = RawMessageInput.model_validate(self.repository.load(row["input_ref"]))
        from .deduplication import article_identity
        message = article_identity(message, source.source_id)
        if source.source_id == 'ibkr_news' and not message.title and row['title']:
            message = message.model_copy(update={'title': row['title']})
        if row["url"] != message.url:
            metadata = {**message.metadata}
            metadata.pop("canonical_resolution", None)
            message = message.model_copy(update={"url": row["url"], "metadata": metadata})
        from .dispatch_store import DispatchStore
        with self.bus.repository._connect() as db:
            first = next(iter(DispatchStore.article(db, key).values()), None)
        binding = resolve_binding(self.bus.repository, first['binding_id']) if first else None
        budget = 90
        started = datetime.fromisoformat(row["first_fetch_at"])
        attempts = json.loads(row["attempts_json"])
        cached = None
        revalidation = None
        if row["result_ref"] and row["body_digest"]:
            prior = RawMessageInput.model_validate(self.repository.load(row["result_ref"]))
            meta = prior.metadata.get("media_enrichment", {})
            revalidation = {
                "content": prior.body,
                "url": prior.url,
                "final_url": prior.url,
                "outcome": meta.get("outcome"),
                "acquired_at": row["acquired_at"],
                "validators": json.loads(row["validators_json"]) or meta.get("validators", {}),
                "diagnostics": meta,
            }
        if row["work_kind"] == "new_article":
            candidate = ArticleBodyResults(self.bus.repository).get(key)
            if not candidate:
                candidate = self.resolved_reuse(message, source.source_id, message.url)
            if not candidate and binding:
                known = self.bus.repository.known_published_article(binding, message)
                old_key = known.metadata.get("article_body_result_key") if known else None
                if old_key:
                    value = ArticleBodyResults(self.bus.repository).get(old_key)
                    if value and ArticleBodyResults.compatible(value, message, source.source_id):
                        candidate = value
                if not candidate and known and known.body:
                    from doxagent.monitoring.media_enrichment import assess_media_body
                    from doxagent.content_enrichment.quality import short_subscription_preview

                    meta = known.metadata.get("media_enrichment", {})
                    full = (
                        meta.get("outcome") in {"FULL", "SHORT_FULL"}
                        or known.metadata.get("content_evidence", {}).get("kind") == "FULL"
                    )
                    if (
                        full
                        and assess_media_body(known.body, known.title).complete_like
                        and not short_subscription_preview(known.body)
                    ):
                        kind = (
                            meta.get("outcome")
                            if meta.get("outcome") in {"FULL", "SHORT_FULL"}
                            else "FULL"
                        )
                        candidate = {
                            "content": known.body,
                            "outcome": kind,
                            "diagnostics": {**meta, "outcome": kind},
                            "final_url": known.url,
                            "url": known.url,
                            "acquired_at": meta.get("body_acquired_at")
                            or known.collected_at.isoformat(),
                            "execution_id": "legacy_raw:" + known.raw_message_id,
                            "first_observed_at": known.first_seen_at.isoformat(),
                        }
            if (
                candidate
                and candidate.get("content")
                and candidate.get("outcome") in {"FULL", "SHORT_FULL"}
                and (source.source_id != 'bloomberg_massive' or verified_subscription_result(candidate))
                and not (
                    candidate.get("language")
                    and message.metadata.get("language")
                    and candidate["language"] != message.metadata["language"]
                )
            ):
                cached = candidate
        return EnrichmentJob(
            job_id="live:" + key,
            intake_key=key,
            poll_run_id="live",
            source=source,
            binding=binding,
            owner_kind="live_article",
            article_id=key,
            message=message,
            provider_raw_hash=str(revision),
            created_at=datetime.fromisoformat(row["first_seen_at"]),
            deadline_at=datetime.fromisoformat(row.get("first_task_at") or row["ready_since"] or row["first_fetch_at"]) + timedelta(seconds=180),
            fetch_budget_seconds=budget,
            first_task_at=datetime.fromisoformat(row.get("first_task_at") or row["ready_since"] or row["first_fetch_at"]),
            first_fetch_at=started,
            ready_since=datetime.fromisoformat(row["ready_since"] or row["first_fetch_at"]),
            budget_started_at=started,
            claim_token=token,
            lease_expires_at=datetime.fromisoformat(row["lease_until"]) if row.get("lease_until") else None,
            status="running",
            attempt_count=row["attempt"],
            fetch_round=row['fetch_round'],
            recovery_wait_started_at=datetime.fromisoformat(row["recovery_wait_started_at"]) if row.get("recovery_wait_started_at") else None,
            recovery_retry_count=row.get("recovery_retry_count",0),
            execution_seq=row["attempt"],
            work_kind=row["work_kind"],
            execution_spent_ms=row['execution_spent_ms'],
            pipeline_version="body_v2.2",
            prior_attempts=attempts,
            result={"live_cached": cached}
            if cached
            else {"live_revalidation": revalidation}
            if revalidation
            else {},
        )

    def resolved_reuse(self, message, source_id, url):
        with self.bus.repository.connection_scope(readonly=True):
            return self._resolved_reuse(message,source_id,url)

    def _resolved_reuse(self, message, source_id, url):
        final = message.model_copy(update={"url": url})
        from .body_results import article_key

        key = article_key(final, source_id)
        with self.bus.repository._connect() as db:
            row = db.execute(
                "SELECT a.* FROM live_articles a WHERE a.article_key=coalesce("
                "(SELECT article_key FROM live_origins WHERE origin_key=?),?) "
                "AND a.result_ref IS NOT NULL AND a.outcome IN ('FULL','SHORT_FULL')",
                ("canonical:" + key, key),
            ).fetchone()
        if row:
            body = RawMessageInput.model_validate(self.repository.load(row["result_ref"]))
            if ((source_id in RELEASE_SOURCES or row["source_id"] in RELEASE_SOURCES)
                    and not verified_release(body.metadata.get("media_enrichment", {}))):
                return None
            candidate = {
                "content": body.body,
                "outcome": row["outcome"],
                "diagnostics": body.metadata.get("media_enrichment", {}),
                "final_url": body.url,
                "url": body.url,
                "acquired_at": row["acquired_at"],
                "execution_id": row["last_result_id"],
            }
        else:
            candidate = ArticleBodyResults(self.bus.repository).resolved_reuse(
                final, source_id, url, new_discovery=True
            )
        if source_id == 'bloomberg_massive' and not verified_subscription_result(candidate):
            return None
        return candidate

    async def finish(self, job, message, outcome=None):
        marker=(job.article_id,str(job.provider_raw_hash),job.claim_token)
        already_active=marker in self.active_claims
        self.active_claims.add(marker)
        try:
            prepared = await self.bus.storage.prepare(
                self.repository.prepare_result, job, message, outcome=outcome
            )
            await self.bus.storage.call(self.repository.commit_result, prepared, _lane_priority=0)
            await asyncio.to_thread(Path(prepared["spool_path"]).unlink, missing_ok=True)
        finally:
            if not already_active:
                self.active_claims.discard(marker)

    async def maintain(self):
        from .test_delivery import maintain,expired_keys
        if time.monotonic() - self._maintenance_at >= 300:
            keys=await self.bus.storage.read(self.bus.repository.bus_read_only,expired_keys,self.repository)
            if keys:
                await self.bus.storage.call(maintain,self.repository,keys,_lane_priority=2)
            await self.bus.storage.call(self.repository.retire_acceptances, _lane_priority=2)
            self._maintenance_at = time.monotonic()


class LiveDeliveryWorker:
    """Fast classification/publication is never held behind an L2 roundtrip."""

    def __init__(self, bus, *, jev=None):
        self.bus = bus
        self.queue = bus.live_queue
        self.repository = self.queue.repository
        self.terms = MonitoringTermsService(bus.repository)
        from .distribution import DistributionWorker

        self.classifier = DistributionWorker(None, bus, self.terms, jev=jev)
        self.task = None
        self.decisions = set()
        self.active_articles = set()
        self._fast_tasks = {}
        self._cpu_slots = asyncio.Semaphore(4)
        self._positive_slots = asyncio.Semaphore(16)
        import threading
        self._prepare_lock = threading.RLock()
        self.configuration_revision = None
        self.configuration_repair_pending = False
        self.configuration_checked_at = 0
        self.work_metrics = Counter()
        self.slow_reported_at = 0
        self.advanced_reported_at = 0
        self.delivery_round = 0

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self.run())

    async def close(self):
        tasks = [*self.decisions] + ([self.task] if self.task else [])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _prepare(self, row, *, messages=None, sources=None, terms=None, bindings=None):
        messages = {} if messages is None else messages
        sources = {} if sources is None else sources
        terms = {} if terms is None else terms
        ref=row['result_ref']
        if ref not in messages:
            from doxagent.content_enrichment.publisher_cleanup import clean_message
            messages[ref] = clean_message(RawMessageInput.model_validate(self.repository.load(ref, shared=True)))
        message = messages[ref]
        if row["source_id"] in RELEASE_SOURCES and (message.body or message.summary):
            media = message.metadata.get("media_enrichment", {})
            if not verified_release(media):
                # A pending delivery may predate the extractor fix. Do not
                # resurrect its old result when a later fetch fails.
                message = message.model_copy(update={"body": None, "summary": None, "metadata": {
                    **message.metadata, "media_enrichment": {**media, "succeeded": False,
                    "outcome": "UNAVAILABLE", "reason": "unverified_release"},
                    "v2_body_completion": {"succeeded": False}}})
        if row['source_id'] not in sources:
            sources[row['source_id']]=self.queue.source(row['source_id']) or self.bus.repository.get_source(row['source_id'])
        source=sources[row['source_id']]
        if source:
            source=source.model_copy(update={"delivery_mode":row.get("delivery_mode","production")})
        if bindings is None:
            binding = resolve_binding(self.bus.repository, row['binding_id'])
        else:
            if row['binding_id'] not in bindings:
                bindings[row['binding_id']] = resolve_binding(self.bus.repository, row['binding_id'])
            binding = bindings[row['binding_id']]
        if (binding and not row.get("raw_id") and row.get("delivery_mode") != "test"
                and not (source and source.acquisition_mode is AcquisitionMode.MASSIVE_DISTRIBUTION)):
            # Massive must classify even an existing publication. Negative and
            # no-body rows need no historical lookup; positive publish still dedups.
            fingerprint = message.metadata.get('v2_body_completion', {}).get('body_fingerprint')
            known, checked = self.bus.repository.publication_match(binding, message, fingerprint=fingerprint)
            row['_publication_lookup'] = (known, checked)
            if known:
                row["raw_id"] = known.raw_message_id
        if row['ticker'] not in terms:
            terms[row['ticker']]=self.terms.get(row['ticker'])
        found = terms[row['ticker']]
        if found:
            # Loading current terms must not relabel an old cached decision.
            row.setdefault('_decision_terms_revision', row['terms_revision'])
            row["terms_revision"] = found[0]
        return message, source, binding, found

    def _prepare_batch(self, rows):
        with self.bus.repository.connection_scope(readonly=True):
            return self._prepare_batch_scoped(rows)

    def _prepare_batch_scoped(self, rows):
        revision = self._configuration_revision()
        with self._prepare_lock:
            if getattr(self, '_prepared_revision', None) != revision:
                self._prepared_revision = revision
                self._batch_sources, self._batch_terms, self._batch_bindings = {}, {}, {}
                self._batch_extra_rules = {}
            sources, terms, bindings = (dict(v) for v in (self._batch_sources,self._batch_terms,self._batch_bindings))
            extra_rules = dict(self._batch_extra_rules)
        messages = {}
        prepared=[]
        text_views = {}
        extra_views = {}
        for row in rows:
            try:
                item = self._prepare(row, messages=messages, sources=sources, terms=terms, bindings=bindings)
                if row['result_ref'] not in text_views:
                    text_views[row['result_ref']] = PreparedText(item[0])
                row['_prepared_text'] = text_views[row['result_ref']]
                row['_extra_rules_cache'] = extra_rules
                row['_prepared_config_revision'] = revision
                row['_extra_text_cache'] = extra_views.setdefault(row['result_ref'], {})
                prepared.append((row, *item))
            except Exception as exc:
                row['_prepare_error']=exc
                prepared.append((row,None,None,None,None))
        with self._prepare_lock:
            if self._prepared_revision == revision:
                self._batch_sources.update(sources)
                self._batch_terms.update(terms)
                self._batch_bindings.update(bindings)
        return prepared

    async def publish(self, row, source, binding, message):
        race = row.get('_relevance_race')
        if race is not None:
            if row['ticker'] in race['passed']:
                return
            race['passed'].add(row['ticker'])
            if race['passed'] >= race['targets']:
                race['all_passed'].set()
        from .extra_relevance import extra_allows

        allowed = True
        if source.acquisition_mode is AcquisitionMode.BY_DISTRIBUTION:
            allowed = await self.bus.storage.cpu(extra_allows, binding, message,
                prepared=row.get('_extra_text_cache'), rules_cache=row.get('_extra_rules_cache'))
        with self._prepare_lock:
            if row.get('_prepared_config_revision') == getattr(self,'_prepared_revision',None):
                getattr(self,'_batch_extra_rules',{}).update(row.get('_extra_rules_cache',{}))
        if not allowed:
            await self._decision(
                None, row, "IRRELEVANT",
                regex=bool(row.get("_positive_regex") or row.get("regex_result")),
                score=row.get("_extra_model_score", row.get("jev_result")),
                error="EXTRA_REGEX_FILTERED",
            )
            return
        if source.acquisition_mode is AcquisitionMode.BY_DISTRIBUTION:
            row['_extra_relevance_checked'] = binding.extra_relevance
        for _ in range(4):
            pending = row.get("_nwd_observation")
            if pending:
                history, item, seconds, stamp, clock = pending
                current = history.stamp(item)
                if current != stamp:
                    clock = history.effective(item)
                    row["_nwd_observation"] = (history, item, seconds, current, clock)
                    md = message.metadata
                    message = message.model_copy(update={"metadata": {
                        **md, "nwd": {**md["nwd"], "publication": clock.model_dump(mode="json")}}})
                if reason := clock.admission(utc_now(), seconds):
                    return await self._decision(None, row, "IRRELEVANT", error="NWD_" + reason)
            prepared = await self.bus.storage.prepare(
                self.repository.prepare_publication, self.bus, row, source, binding, message)
            try:
                result = await self.bus.storage.call(self.repository.publish, prepared,
                    _lane_priority=1 if row['ticker'] == 'NWD' else 0)
            except RuntimeError as exc:
                if str(exc) not in {"live_publication_configuration_changed", "live_publication_terms_changed", "live_publication_extra_relevance_changed"}:
                    raise
                break  # Read current target/configuration on the next pump.
            if result is not False:
                return
            await asyncio.sleep(0)
        await self._decision(None,row,"PENDING",retry=True,
            retry_at=(utc_now()+timedelta(seconds=.05)).isoformat(),
            regex=bool(row.get("_positive_regex") or row.get("regex_result")),
            score=row.get("_extra_model_score",row.get("jev_result")),error="PUBLICATION_CHANGED")

    async def _decision(self, decisions, row, state, **kwargs):
        if decisions is not None:
            decisions.append((row, state, kwargs))
            return
        return await self.bus.storage.call(self.repository.decision, row, state, **kwargs)

    async def process(self, row, prepared=None, decisions=None):
        if row.get('_relevance_race') is not None and row['ticker'] in row['_relevance_race']['passed']:
            return
        if row.get('_prepare_error'):
            raise row['_prepare_error']
        decision_terms = row.get('_decision_terms_revision', row["terms_revision"])
        message, source, binding, found = prepared or await self.bus.storage.prepare(self._prepare, row)
        if not source or not binding or not binding.enabled:
            await self._decision(decisions, row, "CANCELLED")
            return
        if row['ticker'] == 'NWD':
            from doxagent.nwd.bus import process
            return await process(self, row, source, binding, message, decisions)
        if source.source_id == "fda_release" and not row.get("raw_id"):
            from .biopharma_parsers import calendar_entry_current

            meeting = message.raw_payload.get("meeting_metadata")
            if meeting and not calendar_entry_current(meeting, utc_now()):
                await self._decision(
                    decisions, row, "ADMISSION_REJECTED", error="ARCHIVED_FDA_CALENDAR"
                )
                return
        from .distribution_repository import _complete_body_required, _complete_body_verified

        wire = message.metadata.get('wire_material', {})
        if (_complete_body_required(source) or wire and not wire.get('complete')) and not _complete_body_verified(message):
            await self._decision(decisions, row, "NO_PUBLIC_BODY")
            return
        from .google_news_rules import google_requires_relevance
        relevance_required = source.acquisition_mode.shared_distribution or google_requires_relevance(source, binding)
        from .massive_relevance import uses_massive_rules
        massive = uses_massive_rules(source)
        language = ((message.metadata.get("language") if massive or source.delivery_mode == "test" else None) or source.content_language or "en")
        from .massive_relevance import massive_configured, massive_relevant
        if massive and not massive_configured(found[1] if found else None, language):
            await self._decision(decisions, row, "CONFIG_INCOMPLETE", error="MASSIVE_TERMS_MISSING")
            return
        if source.delivery_mode == "production":
            from doxagent.fast_sources import FAST_MATCH_REQUIRED
            if source.source_id in FAST_MATCH_REQUIRED:
                row["_fast_context"] = (found, language)
        if (row.get("raw_id") and not massive) or not relevance_required:
            await self.publish(row, source, binding, message)
            return
        if found is None:
            await self._decision(
                decisions, row, "CONFIG_INCOMPLETE", error="TERMS_MISSING"
            )
            return
        revision, definition = found
        if massive:
            message = message.model_copy(update={"metadata": {**message.metadata, "relevance_filter": "massive_regex", "relevance_terms_revision": revision}})
        model_deadline = decision_model_deadline(row, source)
        model_expired = model_deadline is not None and utc_now() >= model_deadline
        if (
            row.get("decision_digest") == row["body_digest"]
            and decision_terms == revision
            and (row.get("regex_result") or (not massive and (row.get("jev_result") or 0) >= 0.5))
            and (
                not model_expired or row.get('regex_result') or
                (row.get('due_at') and datetime.fromisoformat(row['due_at']) < model_deadline)
            )
        ):
            await self.publish(row, source, binding, message)
            return
        if '_regex_error' in row:
            raise row['_regex_error']
        if '_regex_match' in row:
            matched = row['_regex_match']
        else:
            matcher = massive_relevant if massive else regex_relevant
            view = row.get("_prepared_text") or PreparedText(message)
            row["_prepared_text"] = view
            errors = view.errors
            async with self._cpu_slots:
                matched = await self.bus.storage.cpu(matcher, definition, language, view)
            row["_match_failed"] = errors != view.errors
        if matched:
            row["_positive_regex"] = True
            await self.publish(row, source, binding, message)
        elif model_expired:
            await self._decision(decisions, row, 'IRRELEVANT',
                                        regex=False, error='DECISION_MODEL_EXPIRED')
        elif source.acquisition_mode is not AcquisitionMode.MASSIVE_DISTRIBUTION and ((source.distribution_policy and source.distribution_policy.jev_enabled) or (
            google_requires_relevance(source, binding)
        )):
            if row.get('_relevance_race') is None:
                await self._decision(decisions, row, "L2_DUE", regex=False)
        else:
            await self._decision(decisions, row, "IRRELEVANT", regex=False)

    async def classify(self, rows, *, prepared=None, race=None):
        key = rows[0]["article_key"]
        positive_tasks = []
        try:
            if prepared is None:
                prepared = await self.bus.storage.prepare(self._prepare_batch, rows)
            failed = [r for r in prepared if r[0].get('_prepare_error')]
            for row, *_ in failed:
                await self.bus.storage.call(self.repository.decision,row,'L2_DUE',
                    error=type(row['_prepare_error']).__name__,retry=True)
            prepared = [r for r in prepared if not r[0].get('_prepare_error')]
            eligible = []
            for row, msg, source, binding, found in prepared:
                if source and (row['ticker'] == 'NWD' or source.acquisition_mode is AcquisitionMode.MASSIVE_DISTRIBUTION):
                    # Recovered L2_DUE rows must also obey the regex-only boundary.
                    await self.process(row, (msg, source, binding, found))
                    continue
                deadline = decision_model_deadline(row, source) if source else None
                if deadline is not None and utc_now() >= deadline:
                    # Still honor regex matches and an already accepted timely
                    # result; never send expired rows to the model again.
                    await self.process(row, (msg, source, binding, found))
                else:
                    eligible.append((row, msg, source, binding, found))
            prepared = eligible
            if not prepared:return
            model_started=utc_now().isoformat()
            for row,*_ in prepared:row['_model_started_at']=model_started
            definitions = {
                row["ticker"]: found[1]
                for row, message, source, binding, found in prepared
                if source and binding and found
            }
            message = prepared[0][1]

            async def positive(ticker, score, attempt):
                for row, msg, source, binding, found in prepared:
                    if row["ticker"] == ticker:
                        row['_model_ready_at']=utc_now().isoformat()
                        if race is not None and ticker in race['passed']:
                            continue
                        deadline = decision_model_deadline(row, source)
                        if deadline is not None and utc_now() >= deadline:
                            await self.process(row, (msg, source, binding, found))
                            continue
                        if await self.bus.storage.call(
                            self.repository.decision, row, "PENDING", regex=False, score=score
                        ):
                            row["_extra_model_score"] = score
                            await self._positive_slots.acquire()
                            async def publish_positive(row=row,source=source,binding=binding,msg=msg):
                                try:
                                    await self.publish(row,source,binding,msg)
                                except Exception as exc:
                                    await self.bus.storage.call(self.repository.decision,row,'PENDING',error=type(exc).__name__,retry=True,
                                        regex=bool(row.get('_positive_regex') or row.get('regex_result')),score=row.get('_extra_model_score',row.get('jev_result')))
                                finally:
                                    self._positive_slots.release()
                            positive_tasks.append(asyncio.create_task(publish_positive()))

            if race is None:
                scores, attempts, errors = await self.classifier._jev(message,definitions,on_positive=positive)
            else:
                inference = race['inference'] = asyncio.create_task(
                    self.classifier._jev(message,definitions,on_positive=positive,
                        should_skip=lambda ticker:ticker in race['passed']))
                if race['all_passed'].is_set():inference.cancel()
                try:
                    scores, attempts, errors = await inference
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    scores, attempts, errors = {}, {}, {}
                await race['regex_done'].wait()
            if positive_tasks:
                await asyncio.gather(*positive_tasks)
            for row, msg, source, binding, found in prepared:
                if race is not None:
                    if row['ticker'] in race['passed']:
                        continue
                    if row['ticker'] in race['errors']:
                        await self.bus.storage.call(self.repository.decision,row,'PENDING',
                            error=type(race['errors'][row['ticker']]).__name__,retry=True)
                        continue
                score = scores.get(row["ticker"])
                if score is not None and score >= 0.5:
                    continue
                deadline = decision_model_deadline(row, source)
                if deadline is not None and utc_now() >= deadline:
                    await self.process(row, (msg, source, binding, found))
                    continue
                error = errors.get(row["ticker"])
                permanent = error in {
                    "JEV_INPUT_LIMIT",
                    "JEV_DISABLED",
                    "JEV_HTTP_400",
                    "JEV_HTTP_401",
                    "JEV_HTTP_403",
                    "JEV_HTTP_404",
                    "JEV_HTTP_422",
                }
                await self.bus.storage.call(
                    self.repository.decision,
                    row,
                    "CONFIG_INCOMPLETE"
                    if permanent
                    else "L2_DUE"
                    if row["ticker"] in errors
                    else "IRRELEVANT",
                    regex=False,
                    score=score,
                    error=error,
                    retry=row["ticker"] in errors,
                )
        except Exception as exc:
            for row in rows:
                await self.bus.storage.call(
                    self.repository.decision, row, "L2_DUE", error=type(exc).__name__, retry=True
                )
            raise
        finally:
            for task in positive_tasks:
                if not task.done(): task.cancel()
            await asyncio.gather(*positive_tasks,return_exceptions=True)
            self.active_articles.discard(key)

    def _configuration_revision(self):
        with self.bus.repository._connect() as db:
            return db.execute("SELECT revision FROM bus_configuration WHERE id=1").fetchone()[0]

    async def run_available(self, *, max_seconds=None):
        started = time.monotonic()
        if started - self.advanced_reported_at >= 60:
            engine = self.bus.repository.advanced_dedup
            with engine.lock:
                counters, records, body_bytes = dict(engine.metrics), len(engine.records), engine.body_bytes
            log.info("advanced dedup counters=%s references=%d body_bytes=%d", counters, records, body_bytes)
            log.warning("live throughput totals=%s storage_totals=%s", dict(self.work_metrics), dict(self.bus.storage.metrics))
            self.advanced_reported_at = started
        if time.monotonic() - self.configuration_checked_at >= 1:
            revision = await self.bus.storage.read(self._configuration_revision)
            if revision != self.configuration_revision or self.configuration_repair_pending:
                resumed = await self.bus.storage.call(
                    self.repository.refresh_decisions,
                    restarted=self.configuration_revision is None,
                    _lane_priority=1,
                )
                # The owner deliberately caps each repair at 2048 rows. Finish
                # its remaining batches on later ticks, even without another edit.
                self.configuration_repair_pending = resumed >= 2048
                sources = await self.bus.storage.read(self.bus.repository.list_sources)
                self.bus.repository.advanced_dedup.configure(sources)
                discovery_dedup = getattr(self.bus.repository, '_nwd_dedup', None)
                if discovery_dedup is not None:
                    discovery_dedup.configure(sources)
                self.configuration_revision = revision
            self.configuration_checked_at = time.monotonic()
        for task in tuple(self.decisions):
            if task.done():
                self.decisions.remove(task)
                if not task.cancelled() and task.exception():
                    log.error("live L2 continuation failed: %s", type(task.exception()).__name__)
        for key, task in tuple(self._fast_tasks.items()):
            if task.done():
                self._fast_tasks.pop(key)
                if not task.cancelled() and task.exception():
                    log.error('live article awaiting retry: %s', type(task.exception()).__name__)
        excludes = tuple(self._fast_tasks) + tuple(self.active_articles)
        rows = await self.bus.storage.read(self.bus.repository.bus_read_only,
            self.repository.deliveries, limit=320, exclude_articles=excludes)
        self.delivery_round += 1
        groups = defaultdict(list)
        for row in rows:
            groups[row['article_key']].append(row)
        processed = 0
        started_tasks = []
        for key, group in groups.items():
            if len(self._fast_tasks) >= 8:
                break
            self._fast_tasks[key] = asyncio.create_task(self._process_article(group))
            started_tasks.append(self._fast_tasks[key])
            processed += len(group)
        if len(self.decisions) < 8:
            pending = await self.bus.storage.read(self.bus.repository.bus_read_only,
                self.repository.deliveries, 'L2_DUE', limit=320,
                exclude_articles=tuple(self.active_articles) + tuple(self._fast_tasks))
            groups = defaultdict(list)
            for row in pending:
                groups[row['article_key']].append(row)
            for key, group in list(groups.items())[:8-len(self.decisions)]:
                self.active_articles.add(key)
                self.decisions.add(asyncio.create_task(self.classify(group)))
        # A one-shot caller waits for its submitted work. The resident pump
        # passes max_seconds=0 and never installs a batch execution barrier.
        if max_seconds is None and started_tasks:
            await asyncio.gather(*started_tasks)
        return processed

    def _match_article(self, prepared):
        from .google_news_rules import google_requires_relevance
        from .massive_relevance import uses_massive_rules, massive_configured, massive_relevant
        for row, message, source, binding, found in prepared:
            if row.get('_relevance_race') is not None and row['ticker'] in row['_relevance_race']['passed']:
                continue
            if not source or not binding or not found:
                continue
            if not (source.acquisition_mode.shared_distribution or google_requires_relevance(source,binding)):
                continue
            massive = uses_massive_rules(source)
            language = ((message.metadata.get('language') if massive or source.delivery_mode=='test' else None)
                or source.content_language or 'en')
            if massive and not massive_configured(found[1],language):
                continue
            try:
                view = row.get("_prepared_text") or PreparedText(message)
                errors = view.errors
                row["_regex_match"] = (massive_relevant if massive else regex_relevant)(
                    found[1], language, view)
                if view.errors != errors:
                    row["_match_failed"] = True
                row['_regex_ready_at']=utc_now().isoformat()
            except Exception as exc:
                # Only raise if process reaches the original matching branch.
                row['_regex_error'] = exc

    def _joint_candidates(self, prepared):
        from .distribution_repository import _complete_body_required, _complete_body_verified
        eligible=[]
        for item in prepared:
            row,message,source,binding,found=item
            if (row.get('_prepare_error') or not source or not binding or not binding.enabled or not found
                    or source.acquisition_mode is not AcquisitionMode.BY_DISTRIBUTION
                    or not source.distribution_policy or not source.distribution_policy.jev_enabled
                    or row.get('raw_id')):
                continue
            if _complete_body_required(source) and not _complete_body_verified(message):
                continue
            if source.source_id == 'fda_release':
                from .biopharma_parsers import calendar_entry_current
                meeting=message.raw_payload.get('meeting_metadata')
                if meeting and not calendar_entry_current(meeting,utc_now()):continue
            deadline=decision_model_deadline(row,source)
            if deadline is not None and utc_now() >= deadline:continue
            if (row.get('decision_digest')==row['body_digest']
                    and row.get('_decision_terms_revision',row['terms_revision'])==found[0]
                    and (row.get('regex_result') or (row.get('jev_result') or 0)>=.5)):
                continue
            eligible.append(item)
        return eligible

    async def _process_article(self, rows):
        relevance_started=utc_now().isoformat()
        prepared = await self.bus.storage.prepare(self._prepare_batch, rows)
        for row,*_ in prepared:row['_relevance_started_at']=relevance_started
        joint=self._joint_candidates(prepared) if len(self.decisions)<8 else []
        race=None; model=None; watcher=None
        if joint:
            race=dict(passed=set(),targets={v[0]['ticker'] for v in joint},errors={},
                      regex_done=asyncio.Event(),all_passed=asyncio.Event())
            for item in joint:item[0]['_relevance_race']=race
            self.active_articles.add(rows[0]['article_key'])
            model=asyncio.create_task(self.classify([v[0] for v in joint],prepared=joint,race=race))
            self.decisions.add(model)
            async def stop_unused_model():
                await race['all_passed'].wait()
                inference=race.get('inference')
                if inference is not None and not inference.done():inference.cancel()
            watcher=asyncio.create_task(stop_unused_model())
            model.add_done_callback(lambda _: watcher.cancel())
        decisions=[]; positives=[]
        try:
            async with self._cpu_slots:
                await self.bus.storage.cpu(self._match_article,prepared)
            async def target(row,facts):
                async with self._positive_slots:
                    try:
                        await self.process(row,facts,decisions)
                    except Exception as exc:
                        if row.get('_relevance_race') is not None and row['ticker'] not in race['passed']:
                            race['errors'][row['ticker']]=exc
                        else:
                            await self.bus.storage.call(self.repository.decision,row,'PENDING',
                                error=type(exc).__name__,retry=True,
                                regex=bool(row.get('_positive_regex') or row.get('regex_result')),
                                score=row.get('_extra_model_score',row.get('jev_result')))
            positives=[asyncio.create_task(target(row,facts)) for row,*facts in prepared if row['ticker'] != 'NWD']
            await asyncio.gather(*positives)
            if race is not None:race['regex_done'].set()
            discoveries=[asyncio.create_task(target(row,facts)) for row,*facts in prepared if row['ticker'] == 'NWD']
            positives.extend(discoveries)
            if discoveries:await asyncio.gather(*discoveries)
            elif prepared and hasattr(self.bus.repository, "_nwd_observations"):
                # Expiry may already have removed NWD while ordinary subscribers
                # still obtained a complete body. Observe once, after delivery.
                row, message, source, *_ = prepared[0]
                from doxagent.nwd import SOURCES
                if source and source.source_id in SOURCES and not row.get("_prepare_error"):
                    from doxagent.nwd.observations import complete, proof
                    if complete(message):
                        self.bus.repository._nwd_observations.remember(proof(
                            message, source.source_id, source.delivery_mode, row["first_seen_at"], full=True))
            if decisions:await self.bus.storage.call(self.repository.decisions,decisions)
        finally:
            if race is not None:race['regex_done'].set()
            tasks=list(positives)
            if asyncio.current_task().cancelling():
                tasks += [t for t in (model,watcher) if t is not None]
            for task in tasks:
                if not task.done():task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)

    async def run(self):
        from doxagent.nwd.bus import observations
        # Never wait for cold metadata on either publication path.
        async def warm():
            binding = await asyncio.to_thread(self.bus.repository.get_binding, "NWD:businesswire_massive")
            if binding and binding.enabled:
                await asyncio.to_thread(observations(self.bus.repository).warm, self.repository)

        preload = asyncio.create_task(warm())
        try:
            while True:
                try:
                    processed = await self.run_available(max_seconds=0)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception('live delivery awaiting local recovery')
                    processed = 0
                await asyncio.sleep(0 if processed else .05)
        finally:
            tasks = tuple(self._fast_tasks.values()) + tuple(self.decisions) + (preload,)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
