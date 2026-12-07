"""Explicit Bus backend handoff and bounded target conversion, not a runtime pump."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
from datetime import datetime
from pathlib import Path

from .dispatch_store import DispatchStore
from .live_repository import LiveRepository
from .schema import canonical_json, utc_now


def inspect(repo):
    """Only indexed/current obligation probes; no full history count."""
    with repo._connect() as db:
        body = [
            dict(r)
            for r in db.execute(
                "SELECT article_key,state,work_kind,ready_since,first_fetch_at,due_at,"
                "attempt,execution_spent_ms FROM live_articles WHERE state IN ('FETCH_DUE','FETCHING','COMMIT_DUE') "
                "ORDER BY due_at LIMIT 128"
            )
        ]
        legacy = {}
        for table, where in (
            ("content_enrichment_jobs", "status IN ('queued','running','retry_wait')"),
            (
                "distribution_deliveries",
                "state IN ('WAIT_BODY','PENDING','RUNNING','L2_WAIT','CONFIG_INCOMPLETE')",
            ),
            ("distribution_jev_continuations", "state IN ('PENDING','RUNNING')"),
            ("poll_captures", "status IN ('PENDING','RUNNING')"),
        ):
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                # Existence, not a scan of all old successful receipts.
                legacy[table] = bool(
                    db.execute("SELECT 1 FROM " + table + " WHERE " + where + " LIMIT 1").fetchone()
                )
        return dict(body_sample=body, legacy_obligations=legacy, sample_limit=128)


def migrate_body(repo, *, writers_stopped=False, t0_overrides=None):
    """Old network Owners have actually exited; successful spool wins over timeout."""
    if not writers_stopped:
        raise ValueError("Stop old BODY/Bus claims and confirm actual network owners have exited")
    live = LiveRepository(repo)
    live.install()
    t0_overrides = t0_overrides or {}
    committed = retired_spools = 0
    # This scans only the bounded active result-spool directory, never native-files.
    while True:
        packets = live.pending_spool(None)
        if not packets:
            break
        for packet in packets:
            current = live.get(packet["key"])
            if packet.get("work_kind") in {"capability_resume", "recheck"}:
                Path(packet["spool_path"]).unlink(missing_ok=True)
                retired_spools += 1
                continue
            if not current:
                raise RuntimeError("Normal success spool has no article: " + packet["key"])
            if current.get("last_result_id") == packet["result_id"]:
                Path(packet["spool_path"]).unlink(missing_ok=True)
                continue
            if current['state'] in {'READY', 'MERGED'}:
                # A later authoritative result already settled this obligation.
                # A stranded older packet must not reopen it or publish again.
                Path(packet['spool_path']).unlink(missing_ok=True)
                retired_spools += 1
                continue
            if str(current["input_revision"]) != str(packet["input_revision"]):
                # Existing supersession rule; never attach an old download to new material.
                Path(packet["spool_path"]).unlink(missing_ok=True)
                continue
            if not current.get("claim_token"):
                with repo.transaction() as db:
                    db.execute(
                        "UPDATE live_articles SET claim_token=?,state='FETCHING' WHERE article_key=? "
                        "AND claim_token IS NULL AND input_revision=? AND state IN ('FETCH_DUE','FETCHING','COMMIT_DUE')",
                        (packet["token"], packet["key"], current["input_revision"]),
                    )
                current = live.get(packet["key"])
            if live.commit_result(packet, token=current["claim_token"]):
                committed += 1
                Path(packet["spool_path"]).unlink(missing_ok=True)
            else:
                raise RuntimeError(
                    "Success spool commit deferred; retain original packet: " + packet["key"]
                )
    retired = migrated = 0
    cursor = ""
    while True:
        with repo._connect() as db:
            rows = db.execute(
                "SELECT * FROM live_articles WHERE article_key>? "
                "AND (state IN ('FETCH_DUE','FETCHING','COMMIT_DUE') OR next_check_at IS NOT NULL) "
                "ORDER BY article_key LIMIT 128",
                (cursor,),
            ).fetchall()
        if not rows:
            break
        with repo.transaction() as db:
            for row in rows:
                key = row["article_key"]
                if row["work_kind"] in {"capability_resume", "recheck"}:
                    retired += db.execute(
                        "UPDATE live_articles SET state='READY',claim_token=NULL,lease_until=NULL,"
                        "next_check_at=NULL WHERE article_key=? AND work_kind IN ('capability_resume','recheck')",
                        (key,),
                    ).rowcount
                    continue
                if row["state"] not in {"FETCH_DUE", "FETCHING", "COMMIT_DUE"}:
                    db.execute(
                        "UPDATE live_articles SET next_check_at=NULL WHERE article_key=?", (key,)
                    )
                    continue
                # No earliest-article-age fallback for a later content update.
                t0 = row["first_task_at"] or t0_overrides.get(key) or row["ready_since"]
                if not t0 and not row["attempt"] and not row["fetch_round"]:
                    t0 = row["due_at"]
                if not t0:
                    raise ValueError("Active obligation requires verified task clock: " + key)
                datetime.fromisoformat(t0.replace("Z", "+00:00"))
                from doxagent.content_enrichment.budget import recovery_spent

                spent = recovery_spent(
                    row["execution_spent_ms"],
                    json.loads(row["budget_checkpoint"]) if row["budget_checkpoint"] else None,
                )
                migrated += db.execute(
                    "UPDATE live_articles SET first_task_at=?,execution_spent_ms=?,budget_checkpoint=NULL,state='FETCH_DUE',"
                    "claim_token=NULL,lease_until=NULL,next_check_at=NULL WHERE article_key=? AND input_revision=?",
                    (t0, spent, key, row["input_revision"]),
                ).rowcount
            cursor = rows[-1]["article_key"]
    legacy_migrated = 0
    legacy_cursor = ''
    while True:
        with repo._connect() as db:
            rows=db.execute("SELECT job_id,data_json FROM content_enrichment_jobs WHERE status IN ('queued','running','retry_wait') "
                "AND coalesce(json_extract(data_json,'$.work_kind'),'new_article') NOT IN ('recheck','capability_resume') "
                "AND job_id>? ORDER BY job_id LIMIT 128",(legacy_cursor,)).fetchall()
        if not rows:
            break
        with repo.transaction() as db:
            for row in rows:
                packet=json.loads(row['data_json'])
                # Some old producers used discovery time for created_at. Never
                # silently turn that ambiguous field into a new task deadline.
                t0=packet.get('first_task_at') or t0_overrides.get(row['job_id']) or packet.get('ready_since')
                if not t0:
                    raise ValueError('Legacy task requires verified first-task clock: '+row['job_id'])
                clock=datetime.fromisoformat(t0.replace('Z','+00:00'))
                if clock.utcoffset() is None:
                    raise ValueError('Task clock requires UTC offset: '+row['job_id'])
                from datetime import timedelta
                from doxagent.content_enrichment.budget import recovery_spent
                spent=recovery_spent(packet.get('execution_spent_ms',0),packet.get('result',{}).get('budget_checkpoint'))
                status='retry_wait' if packet.get('status')=='running' else packet['status']
                db.execute("UPDATE content_enrichment_jobs SET status=?,lease_expires_at=NULL,data_json=json_set(data_json,"
                    "'$.status',?,'$.first_task_at',?,'$.deadline_at',?,'$.fetch_budget_seconds',90,'$.execution_spent_ms',?,"
                    "'$.claim_token',NULL,'$.lease_expires_at',NULL,'$.result.budget_checkpoint',NULL) WHERE job_id=?",
                    (status,status,t0,(clock+timedelta(seconds=180)).isoformat(),spent,row['job_id']))
                legacy_migrated+=1
        legacy_cursor=rows[-1]['job_id']
    # Legacy cap jobs are technical obligations. Normal frozen/JEV work remains
    # explicitly visible to the finite legacy drain rather than being expired.
    with repo.transaction() as db:
        db.execute(
            "UPDATE content_enrichment_jobs SET status='completed',lease_expires_at=NULL,"
            "data_json=json_set(data_json,'$.status','completed','$.lease_expires_at',NULL,'$.claim_token',NULL,"
            "'$.result',json('{\"outcome\":\"HISTORICAL_BODY_RETIRED\"}')) "
            "WHERE status IN ('queued','running','retry_wait') AND "
            "json_extract(data_json,'$.work_kind') IN ('recheck','capability_resume')"
        )
        # Re-establish the finite drain until finish-legacy has checked Runtime frozen receipts.
        db.execute(
            "DELETE FROM live_migrations WHERE name IN ('legacy-body-complete','legacy-intake-distribution-complete')"
        )
        db.execute(
            "INSERT OR REPLACE INTO live_migrations VALUES(?,?)",
            ("first-body-budget-v3", utc_now().isoformat()),
        )
    return dict(
        normal_tasks=migrated,
        legacy_normal_tasks=legacy_migrated,
        retired_cap=retired,
        successful_spools=committed,
        retired_spools=retired_spools,
    )


def compact_targets(repo, *, limit=32, writers_stopped=False):
    """One article transaction at a time; no stale positive row can be compressed."""
    with repo._connect() as db:
        marker = db.execute("SELECT completed_at FROM live_migrations WHERE name='compact-targets-cursor'").fetchone()
        cursor = marker[0] if marker else ''
        keys = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT article_key FROM live_deliveries WHERE article_key>? "
                "ORDER BY article_key LIMIT ?",
                (cursor, limit),
            )
        ]
    with repo.transaction() as db:
        if not writers_stopped and not db.execute("SELECT 1 FROM live_migrations WHERE name='compact-targets-active'").fetchone():
            raise ValueError("Confirm old direct SQL writers exited before activating compact targets")
        db.execute("INSERT OR IGNORE INTO live_migrations VALUES('compact-targets-active',?)", (utc_now().isoformat(),))
    converted = 0
    for key in keys:
        with repo.transaction() as db:
            before = db.execute(
                "SELECT count(*) FROM live_deliveries WHERE article_key=?", (key,)
            ).fetchone()[0]
            # Latest rows are read inside the same short write transaction. Existing
            # formal refs/claims stay hot; no stale pre-read writes or deletion CDC.
            article = db.execute(
                "SELECT state,last_error FROM live_articles WHERE article_key=?", (key,)
            ).fetchone()
            if article and article[0] == "MERGED":
                if not article[1] or article[1] == key:
                    raise RuntimeError("Canonical merge requires valid target: " + key)
                DispatchStore.merge(db, key, article[1])
            else:
                DispatchStore.save(db, key, DispatchStore.article(db, key))
            after = db.execute(
                "SELECT count(*) FROM live_deliveries WHERE article_key=?", (key,)
            ).fetchone()[0]
            converted += before - after
    # Old direct writers exited before activation; new writes already use the
    # adapter. Advance only after committing every original key in this batch.
    if keys:
        with repo.transaction() as db:
            db.execute("INSERT OR REPLACE INTO live_migrations VALUES('compact-targets-cursor',?)", (keys[-1],))
    return dict(articles=len(keys), compacted_targets=converted, done=not keys,
                cursor=keys[-1] if keys else cursor)


def resume_legacy_decisions(repo, *, writers_stopped=False, limit=32):
    """Recover orphaned L2_WAIT using the original frozen source/terms/binding.

    Existing continuations drain first, so no full continuation payload scan or
    second model owner is needed. This operation never changes run admission.
    """
    if not writers_stopped:
        raise ValueError("Stop old Distribution owners before recovering orphaned model waits")
    with repo.transaction() as db:
        if db.execute(
            "SELECT 1 FROM distribution_jev_continuations WHERE state IN ('PENDING','RUNNING') LIMIT 1"
        ).fetchone():
            raise ValueError("Drain existing JEV continuations before recovering orphaned waits")
        ids = [
            r[0]
            for r in db.execute(
                "SELECT d.delivery_id FROM distribution_deliveries d "
                "JOIN distribution_runs r USING(run_id) JOIN distribution_articles a USING(article_id) "
                "WHERE d.state='L2_WAIT' AND (d.lease_until IS NULL OR d.lease_until<=?) "
                "AND r.status NOT IN ('EXPIRED','ABANDONED') AND a.body_state='READY' LIMIT ?",
                (utc_now().isoformat(), max(1, min(128, limit))),
            )
        ]
        db.executemany(
            "UPDATE distribution_deliveries SET state='PENDING',claim_token=NULL,lease_until=NULL "
            "WHERE delivery_id=? AND state='L2_WAIT'",
            [(i,) for i in ids],
        )
    return {"resumed_original_deliveries": ids}


def finish_legacy(repo, *, runtime_path):
    import sqlite3

    with closing(
        sqlite3.connect(Path(runtime_path).resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    ) as runtime:
        # Future/frozen source tasks may still carry the original run/poll receipt.
        pending = runtime.execute(
            "SELECT 1 FROM runtime_tasks WHERE kind IN ('SOURCE_SWEEP','SWEEP') "
            "AND status NOT IN ('SUCCEEDED','FAILED') AND "
            "(json_extract(receipt,'$.distribution_run_id') IS NOT NULL "
            "OR json_extract(receipt,'$.poll_run_id') IS NOT NULL) LIMIT 1"
        ).fetchone()
        if pending:
            raise ValueError(
                "Original frozen source receipt still requires its legacy continuation"
            )
    snapshot = inspect(repo)
    if any(snapshot["legacy_obligations"].values()):
        raise ValueError(
            "Drain/transfer genuine frozen, future due and JEV obligations before retiring old writers"
        )
    with repo.transaction() as db:
        db.execute(
            "INSERT OR REPLACE INTO live_migrations VALUES(?,?)",
            ("legacy-body-complete", utc_now().isoformat()),
        )
        db.execute(
            "INSERT OR REPLACE INTO live_migrations VALUES(?,?)",
            ("legacy-intake-distribution-complete", utc_now().isoformat()),
        )
    return {"legacy_writers_retired": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["check", "install-compat", "body", "targets", "resume-legacy-decisions", "finish-legacy"]
    )
    parser.add_argument("bus", type=Path)
    parser.add_argument("--writers-stopped", action="store_true")
    parser.add_argument("--t0-overrides", type=Path)
    parser.add_argument("--limit", type=int, default=32)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    from .repository import MessageBusV2Repository

    repo = MessageBusV2Repository(args.bus, initialize=False)
    if args.command == "check":
        result = inspect(repo)
    elif args.command == "install-compat":
        from doxagent.v2_read.outbox import SourceOutbox
        from .collection_plane.config import install_revision
        install_revision(repo)
        LiveRepository(repo).install()
        SourceOutbox(repo.path,'bus').migrate()
        with repo._connect() as db:
            active = bool(db.execute("SELECT 1 FROM live_migrations WHERE name='compact-targets-active'").fetchone())
        result={'installed_read_compatibility':True,'compact_backend_activated':active}
    elif args.command == "body":
        result = migrate_body(
            repo,
            writers_stopped=args.writers_stopped,
            t0_overrides=json.loads(args.t0_overrides.read_text(encoding="utf-8"))
            if args.t0_overrides
            else None,
        )
    elif args.command == "targets":
        from doxagent.v2_read.outbox import SourceOutbox

        LiveRepository(repo).install()
        SourceOutbox(repo.path, "bus").migrate()
        result = compact_targets(repo, limit=max(1, min(128, args.limit)),writers_stopped=args.writers_stopped)
    elif args.command == "resume-legacy-decisions":
        result = resume_legacy_decisions(
            repo, writers_stopped=args.writers_stopped, limit=args.limit
        )
    else:
        if not args.runtime:
            parser.error("--runtime is required to prove frozen receipts no longer use old writers")
        result = finish_legacy(repo, runtime_path=args.runtime)
    print(canonical_json(result))


if __name__ == "__main__":
    main()
