"""Explicit, offline schema-2 handoff. Never infer cursor order from opaque tokens."""

from __future__ import annotations

import argparse
from contextlib import closing
import json
import sqlite3
from pathlib import Path

from ..schema import canonical_json, sha256_text, utc_now
from .lean_store import OBSERVATION, SCHEMA


def inspect(path, sources):
    """Small current-state snapshot; no history scan and no mutation."""
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        db.execute("BEGIN")
        rows = db.execute("SELECT * FROM units").fetchall()
        groups = {}
        for row in rows:
            source = sources.get(row["source_id"])
            if source is None:
                if row["required"] >= 0:
                    raise ValueError("Missing active source: " + row["source_id"])
                continue
            state = json.loads(row["state"])
            ref = state.pop("checkpoint_ref", None)
            if ref:
                checkpoint = db.execute(
                    "SELECT checkpoint FROM physical_checkpoints WHERE identity=?", (ref,)
                ).fetchone()
                if checkpoint is None:
                    raise ValueError("Missing referenced checkpoint: " + ref)
                state["checkpoint"] = json.loads(checkpoint[0])
            # Nonshared tasks retain their binding identity. Native Benzinga batches
            # are rebuilt by the unchanged planner from these logical HEAD states.
            identity = (
                source.source_id
                if source.acquisition_mode.shared_distribution and row["required"] >= 0
                else row["binding_id"]
            )
            work = canonical_json([identity, row["unit"]])
            groups.setdefault(work, []).append(dict(row) | {"decoded": state})
        plans = []
        for work, members in groups.items():
            # A retired generation is not allowed to replace a current generation.
            active = [m for m in members if m["required"] >= 0]
            selected = active or members
            checkpoints = {canonical_json(m["decoded"].get("checkpoint", {})) for m in selected}
            generations = {m["generation"] for m in selected}
            if len(checkpoints) != 1 or len(generations) != 1:
                raise ValueError("Work requires Adapter-specific safe reconciliation: " + work)
            state = dict(selected[0]["decoded"])
            if selected[0]["unit"].startswith("IR:"):
                endpoint = next(
                    (
                        e
                        for e in sources[selected[0]["source_id"]].default_parameters.get(
                            "endpoints", []
                        )
                        if "IR:" + e["endpoint_id"] == selected[0]["unit"]
                    ),
                    None,
                )
                if endpoint:
                    state["_ir_endpoint"] = endpoint
            # Keep member-local bootstrap/required; the physical cursor alone is shared.
            roster = {
                m["binding_id"]: dict(
                    ticker=m["ticker"],
                    required=m["required"],
                    bootstrap_complete=m["decoded"].get("bootstrap_complete", False),
                )
                for m in members
            }
            generation = selected[0]["generation"]
            pid = sha256_text(canonical_json([work, generation, roster]))
            plans.append(
                (
                    work,
                    selected[0]["source_id"],
                    selected[0]["unit"],
                    pid,
                    state,
                    generation,
                    roster,
                )
            )
        pending = db.execute("SELECT count(*) FROM captures WHERE status='PENDING'").fetchone()[0]
        return plans, pending
    finally:
        db.close()


def migrate(path, sources, *, writers_stopped=False):
    if not writers_stopped:
        raise ValueError("Stop actual Collector/Bridge/maintenance writers before handoff")
    path = Path(path)
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as receipt_db:
        activated = receipt_db.execute("SELECT value FROM meta WHERE key='lean_writer_activated'").fetchone()
    if activated:
        return {'schema':3,'already_activated':True,'original_transfer':json.loads(activated[0])}
    plans, expected = inspect(path, sources)
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        # The release Owner must keep old binaries stopped for the entire operation.
        # An EXCLUSIVE transaction alone cannot prevent an unaware binary waking later.
        db.executescript(SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        try:
            marker = db.execute(
                "SELECT value FROM meta WHERE key='lean_writer_activated'"
            ).fetchone()
            if marker:
                raise ValueError("New writer already activated; cannot replay legacy snapshot")
            db.execute("INSERT OR REPLACE INTO meta VALUES('lean_pending_copy',?)", (canonical_json({'rowid':0}),))
            db.execute("DELETE FROM collector_work")
            db.execute("DELETE FROM collector_plan")
            for work, source, unit, pid, state, generation, members in plans:
                db.execute(
                    "INSERT INTO collector_plan VALUES(?,?,?,?)",
                    (pid, work, generation, canonical_json(members)),
                )
                db.execute(
                    "INSERT INTO collector_work VALUES(?,?,?,?,?,0,?)",
                    (
                        work,
                        source,
                        unit,
                        pid,
                        canonical_json({k: v for k, v in state.items() if k not in OBSERVATION}),
                        canonical_json({k: v for k, v in state.items() if k in OBSERVATION}),
                    ),
                )
            db.commit()
        except BaseException:
            db.rollback()
            raise
        # Entire final pending set, including future not_before, with original IDs.
        # Bounded commits are safe because no new backend consumes before activation.
        db.execute("DELETE FROM capture_inbox")
        cursor = 0
        copied = 0
        while True:
            rows = db.execute(
                "SELECT c.rowid old_rowid,c.*,"
                "(SELECT due_at FROM cycles y WHERE y.run_id=c.run_id||':'||c.binding_id) poll_due_at "
                "FROM captures c WHERE c.status='PENDING' AND c.rowid>? ORDER BY c.rowid LIMIT 128",
                (cursor,),
            ).fetchall()
            if not rows:
                break
            db.execute("BEGIN IMMEDIATE")
            try:
                for row in rows:
                    source = sources[row["source_id"]]
                    work = canonical_json(
                        [
                            source.source_id
                            if source.acquisition_mode.shared_distribution
                            else row["binding_id"],
                            row["unit"],
                        ]
                    )
                    plan = db.execute(
                        "SELECT plan_id FROM collector_work WHERE work_id=?", (work,)
                    ).fetchone()
                    db.execute(
                        "INSERT INTO capture_inbox VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            row["capture_id"],
                            row["run_id"],
                            work,
                            plan[0] if plan else None,
                            row["source_id"],
                            row["binding_id"],
                            row["ticker"],
                            row["unit"],
                            row["observed_at"],
                            row["committed_at"],
                            row["request_started_at"],
                            row["poll_due_at"],
                            row["source_version"],
                            row["binding_version"],
                            row["targets_json"] or "[]",
                            row["payload"],
                            row["not_before"] or row["committed_at"],
                            row["last_error"],
                        ),
                    )
                cursor = rows[-1]["old_rowid"]
                copied += len(rows)
                db.execute(
                    "INSERT OR REPLACE INTO meta VALUES('lean_pending_copy',?)",
                    (canonical_json({"rowid": cursor}),),
                )
                db.commit()
            except BaseException:
                db.rollback()
                raise
        if copied != expected:
            raise RuntimeError("Pending set changed during frozen handoff")
        mismatch = db.execute(
            "SELECT 1 FROM captures c LEFT JOIN capture_inbox n USING(capture_id) "
            "WHERE c.status='PENDING' AND (n.capture_id IS NULL OR n.payload<>c.payload "
            "OR n.targets_json<>coalesce(c.targets_json,'[]') OR n.observed_at<>c.observed_at "
            "OR n.not_before<>coalesce(c.not_before,c.committed_at)) LIMIT 1"
        ).fetchone()
        surplus = db.execute(
            "SELECT 1 FROM capture_inbox n LEFT JOIN captures c USING(capture_id) "
            "WHERE c.capture_id IS NULL OR c.status<>'PENDING' LIMIT 1"
        ).fetchone()
        if mismatch or surplus:
            raise RuntimeError("Pending identity/payload/targets/clock changed during handoff")
        # Exact cache and long-lived first_seen are retained in-place, not recoded.
        # inputs can be large; rename swaps it without a whole-table copy.
        db.execute("BEGIN IMMEDIATE")
        try:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inputs'"
            ).fetchone():
                db.execute("DROP TABLE input_seen")
                db.execute("ALTER TABLE inputs RENAME TO input_seen")
            db.execute(
                "INSERT OR REPLACE INTO meta VALUES('schema',?)", (canonical_json({"version": 3}),)
            )
            db.execute(
                "INSERT OR REPLACE INTO meta VALUES('lean_writer_activated',?)",
                (canonical_json({"at": utc_now().isoformat(), "pending": copied}),),
            )
            db.execute("DELETE FROM meta WHERE key='lean_pending_copy'")
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return {
        "schema": 3,
        "physical_work": len(plans),
        "pending": copied,
        "legacy_raw_retained_until_bounded_retirement": True,
    }


def abort_handoff(path, *, writers_stopped=False):
    if not writers_stopped:
        raise ValueError('Stop actual old/new owners before aborting a staged handoff')
    with closing(sqlite3.connect(path)) as db, db:
        if db.execute("SELECT 1 FROM meta WHERE key='lean_writer_activated'").fetchone():
            raise ValueError('Schema 3 is authoritative; do not roll back its live input to the old snapshot')
        db.execute("DELETE FROM meta WHERE key='lean_pending_copy'")
    return {'legacy_authority_retained':True,'staging':'not_consumed_and_replaced_by_next_handoff'}


def check(path, sources):
    # Once active, retired schema-2 rows no longer describe the current Work.
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True)) as db:
        activated = db.execute(
            "SELECT value FROM meta WHERE key='lean_writer_activated'"
        ).fetchone()
    if activated:
        return dict(schema=3, already_activated=True,
                    original_transfer=json.loads(activated[0]), check_only=True)
    plans, pending = inspect(path, sources)
    return dict(physical_work=len(plans), pending=pending, check_only=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("acquisition", type=Path)
    parser.add_argument("--bus", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--abort-handoff",action="store_true")
    parser.add_argument("--writers-stopped", action="store_true")
    args = parser.parse_args()
    from ..repository import MessageBusV2Repository

    sources = {
        s.source_id: s for s in MessageBusV2Repository(args.bus, initialize=False).list_sources()
    }
    if args.abort_handoff:
        result=abort_handoff(args.acquisition,writers_stopped=args.writers_stopped)
    elif args.apply:
        result = migrate(args.acquisition, sources, writers_stopped=args.writers_stopped)
    else:
        result = check(args.acquisition, sources)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
