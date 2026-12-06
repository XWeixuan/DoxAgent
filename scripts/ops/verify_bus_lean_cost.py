"""Isolated SQLite representation costs; no production reads/writes or network.

This measures actual implementations on temporary files. It does not predict
production cgroup CPU, source coverage, BODY success or Chrome RSS.
"""

import argparse
import json
import sqlite3
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from contextlib import closing, nullcontext

from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
from doxagent.message_bus_v2.collection_plane.store import LegacyAcquisitionStore
from doxagent.message_bus_v2.dispatch_store import DispatchStore
from doxagent.message_bus_v2.live_repository import LiveRepository, SCHEMA
from doxagent.message_bus_v2.schema import AcquisitionMode, utc_now


def collector(root, count, rounds, legacy):
    source = SimpleNamespace(
        source_id="shared",
        version=1,
        default_parameters={},
        acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
    )
    targets = [
        SimpleNamespace(
            binding_id=f"T{i}:shared",
            ticker=f"T{i}",
            version=1,
            polling=SimpleNamespace(target_interval_seconds=30),
        )
        for i in range(count)
    ]
    store = (LegacyAcquisitionStore if legacy else AcquisitionStore)(
        root / ("old.db" if legacy else "new.db"), initialize=True
    )
    now = utc_now()
    state = dict(
        checkpoint={"cursor": "unchanged"},
        bootstrap_complete=True,
        target_due_at=now.isoformat(),
        schedule_interval_seconds=30,
    )
    if legacy:
        for binding in targets:
            store.save_unit(source, binding, "HEAD", state, "g")
    else:
        states = {(b.binding_id, "HEAD"): dict(state=state, required=1) for b in targets}
        store.configure_work(source, targets, "HEAD", "g", states, physical_key=("shared", "HEAD"))
    sql = []
    try:
        with store.connection_scope() if legacy else nullcontext():
            with store.connect(write=True) as db:
                db.set_trace_callback(sql.append)
            sql.clear()
            start = time.process_time()
            wall = time.perf_counter()
            for i in range(rounds):
                store.start(source, targets, "HEAD", str(i), now, now, 30)
                store.finish(
                    source,
                    targets,
                    "HEAD",
                    state,
                    "g",
                    run_id=str(i),
                    due=now,
                    dispatched=now,
                    requests=[
                        dict(
                            role="listing",
                            physical_request_id=str(i),
                            proof_basis="TRANSPORT_SEND",
                            list_validated=True,
                            status_code=304,
                            response_received_at=now.isoformat(),
                        )
                    ],
                    valid=True,
                )
            if not legacy:
                store.flush()
            elapsed = time.perf_counter() - wall
            cpu = time.process_time() - start
        with closing(sqlite3.connect(store.path)) as db:
            pages = (
                db.execute("PRAGMA page_count").fetchone()[0]
                * db.execute("PRAGMA page_size").fetchone()[0]
            )
        return dict(
            targets=count,
            rounds=rounds,
            wall_ms=round(elapsed * 1000, 2),
            cpu_ms=round(cpu * 1000, 2),
            commits=sum(x.startswith("COMMIT") for x in sql),
            writer_connection_statements=len(sql),
            database_pages_bytes=pages,
        )
    finally:
        store.close()


def distribution(root, count):
    path = root / "dispatch.db"
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE collection_acceptances(capture_id TEXT PRIMARY KEY,accepted_at TEXT)")
    db.executescript(SCHEMA)
    LiveRepository.migrate(db)
    db.execute("INSERT INTO live_migrations VALUES('compact-targets-active','2026-12-07')")
    values = {
        str(i): dict(
            article_key="article",
            ticker=str(i),
            source_id="source",
            binding_id=f"T{i}:source",
            terms_revision=1,
            admission_json='{"mode":"REALTIME"}',
            bootstrap=0,
            state="WAIT_BODY",
            due_at="2026-12-07",
            created_at="2026-12-07",
        )
        for i in range(count)
    }
    start = time.process_time()
    before = db.total_changes
    DispatchStore.save(db, "article", values)
    for row in values.values():
        row["state"] = "IRRELEVANT"
    DispatchStore.save(db, "article", values)
    db.commit()
    result = dict(
        targets=count,
        cpu_ms=round((time.process_time() - start) * 1000, 3),
        changed_rows=db.total_changes - before,
        hot_rows=db.execute("SELECT count(*) FROM live_deliveries").fetchone()[0],
        cold_bytes=db.execute(
            "SELECT length(targets_json)+length(contexts_json) FROM live_negative_facts"
        ).fetchone()[0],
    )
    db.close()
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=30)
    args = parser.parse_args()
    report = {"scope": "ISOLATED_REPRESENTATION_ONLY", "collector": [], "distribution": []}
    for n in (23, 46, 92):
        with tempfile.TemporaryDirectory(prefix="dox-lean-cost-") as directory:
            root = Path(directory)
            report["collector"].append(
                dict(
                    legacy=collector(root, n, args.rounds, True),
                    lean=collector(root, n, args.rounds, False),
                )
            )
            report["distribution"].append(distribution(root, n))
    print(json.dumps(report, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
