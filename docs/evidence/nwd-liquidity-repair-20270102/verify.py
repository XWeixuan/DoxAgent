"""Isolated checks using production receipts and a read-only NWD Case copy.

Run in the accepted candidate image with /data read-only and /evidence writable.
No IBKR calls, model calls, production faults or production Case writes.
"""

import hashlib
import json
import shutil
import sqlite3
import statistics
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from doxagent.nwd.liquidity import LiquidityReader
from doxagent.nwd.liquidity_batch import build, publish, published_index
from doxagent.nwd.liquidity_collect import atomic
from doxagent.nwd.repository import NwdRepository
from doxagent.persistent_runtime_v2.journal import RuntimeJournal

source = Path("/data/nwd/liquidity")
universe = json.loads(Path("/app/src/doxagent/nwd/securities.json").read_bytes())
entry = json.loads((source / "index.json").read_bytes())["versions"][0]
original = json.loads((source / "versions" / Path(entry["file"]).with_suffix(".json")).read_bytes())
monday = datetime.fromisoformat(original["effective_from"]).date()
now = datetime.fromisoformat(original["effective_from"])
result = dict(at=datetime.now(UTC).isoformat(), securities=len(universe["securities"]))

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    shutil.copytree(source / "versions", root / "versions")
    shutil.copyfile(source / "index.json", root / "index.json")
    t = time.perf_counter()
    reader = LiquidityReader(root, universe["version"], symbols=original["rows"])
    reader.reload()
    result["normal_load_ms"] = (time.perf_counter() - t) * 1000
    assert all(
        reader.lookup(s, now, now)["status"] == r["status"] for s, r in original["rows"].items()
    )
    (root / "index.json").write_text("{broken")
    t = time.perf_counter()
    cold = LiquidityReader(root, universe["version"], symbols=original["rows"])
    cold.reload()
    result["cold_recovery_ms"] = (time.perf_counter() - t) * 1000
    assert cold.health["status"] == "RECOVERED"
    assert all(cold.lookup(s, now, now) == reader.lookup(s, now, now) for s in original["rows"])
    assert published_index(root)["versions"] == [entry]
    before = now - timedelta(seconds=1)
    assert cold.lookup("RIME", before, before)["reasons"] == ["NOT_EFFECTIVE_YET"]
    result["corrupt_index_cold_start_and_repair"] = "PASS"
    t = time.perf_counter()
    current = build(root, source / "runs" / str(monday), universe, monday)
    result["build_ms"] = (time.perf_counter() - t) * 1000
    assert current["rows"] == original["rows"]
    result["full_receipt_summary"] = current["summary"]
    publish(root, current)
    old_index = (root / "index.json").read_bytes()

    # A healthy sentinel plus widespread failure must not replace that valid list.
    failed = root / "failed"
    for item in universe["securities"]:
        s = item["symbol"]
        name = hashlib.sha256(s.encode()).hexdigest()[:24] + ".json"
        if s == "AAPL":
            p = failed / "receipts" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.symlink_to(source / "runs" / str(monday) / "receipts" / name)
        else:
            atomic(failed / "receipts" / name, dict(error="SIMULATED_IBKR_FAILURE"))
    try:
        build(root, failed, universe, monday)
        raise AssertionError("mass failure accepted")
    except ValueError as exc:
        assert "SYSTEMIC_DATA_FAILURE: current=1, total=5159" in str(exc)
        result["systemic_failure_rejection"] = str(exc)
    assert (root / "index.json").read_bytes() == old_index

    # Copy only NWD facts; never open the live SQLite file for writes.
    live = sqlite3.connect("file:/data/runtime/runtime.sqlite3?mode=ro", uri=True)
    facts = live.execute(
        "select namespace,key,payload from runtime_values where namespace in "
        "('nwd_cases','nwd_pending','nwd_control')"
    ).fetchall()
    live.close()
    journal = RuntimeJournal(root / "runtime.db")
    with journal.transaction(expand=False) as db:
        db.executemany("insert or replace into runtime_values values(?,?,?)", facts)
    repo = NwdRepository(journal)
    t = time.perf_counter()
    repo.pending()
    result["real_history_initial_reconcile_ms"] = (time.perf_counter() - t) * 1000
    assert journal.get("nwd_control", "pending_v1") == {"ready": True}
    journal.set("nwd_cases", "acceptance-active", dict(status="W3_RUNNING"))
    journal.set("nwd_cases", "acceptance-ack", dict(status="NO_TRADE", ack_pending=True))
    journal.set("nwd_pending", "acceptance-orphan", {})
    renewed = NwdRepository(journal)
    keys = renewed.pending()
    assert "acceptance-active" in keys and "acceptance-ack" in keys
    assert "acceptance-orphan" not in keys
    result["real_history_rollback_reupgrade"] = "PASS"

    with journal.transaction(expand=False) as db:
        db.executemany(
            "insert into runtime_values values('nwd_cases',?,?)",
            ((f"growth:{i}", '{"status":"NO_TRADE"}') for i in range(300000)),
        )
    large = NwdRepository(journal)
    t = time.perf_counter()
    assert large.pending() == keys
    result["growth_300k_once_reconcile_ms"] = (time.perf_counter() - t) * 1000
    traced, times = [], []
    with journal.transaction(write=False, expand=False) as db:
        db.set_trace_callback(traced.append)
    for _ in range(200):
        t = time.perf_counter()
        assert large.pending() == keys
        times.append((time.perf_counter() - t) * 1000)
    with journal.transaction(write=False, expand=False) as db:
        db.set_trace_callback(None)
    assert not any("nwd_cases" in sql for sql in traced)
    result["growth_steady_pending_ms"] = dict(
        median=statistics.median(times), p99=sorted(times)[197], max=max(times),
        historical_queries=0, iterations=200,
    )

atomic("/evidence/offline-real.json", result)
print(json.dumps(result))
