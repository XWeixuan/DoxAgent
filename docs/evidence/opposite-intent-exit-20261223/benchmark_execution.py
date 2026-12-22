import asyncio
import json
import sqlite3
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from doxagent.trade_execution import groups
from tests.test_trade_execution import run_job
from tests.test_trade_execution_shared_equity import setup_shared

base = Path(sys.argv[1])
base.mkdir(parents=True, exist_ok=True)
clock, repo, revision, executor, broker = setup_shared(base)
calls = Counter()
for name in ["sync", "quote", "what_if", "submit", "cancel"]:
    original = getattr(broker, name)
    def counted(*args, _name=name, _function=original, **kwargs):
        calls[_name] += 1
        return _function(*args, **kwargs)
    setattr(broker, name, counted)

stats = Counter()
writes = []
transaction = repo.journal.transaction

@contextmanager
def measured(*args, **kwargs):
    write = kwargs.get("write", True)
    began = time.perf_counter()
    try:
        with transaction(*args, **kwargs) as db:
            if write:
                def trace(sql):
                    if sql.lstrip().split(" ", 1)[0].upper() in {"UPDATE", "INSERT", "DELETE", "REPLACE"}:
                        stats["write_statements_including_triggers"] += 1
                db.set_trace_callback(trace)
            try:
                yield db
            finally:
                if write:
                    db.set_trace_callback(None)
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            stats["busy"] += 1
        raise
    finally:
        stats["write_transactions" if write else "read_transactions"] += 1
        if write:
            writes.append((time.perf_counter() - began) * 1000)

repo.journal.transaction = measured

def value(identity, ticker="MU"):
    return dict(intent_id=identity, case_id="case:" + identity, ticker=ticker,
                status="READY", runtime_mode="REALTIME", w3_contract_version="persistent-runtime.w3.v6",
                released_at=clock().isoformat(), expires_at=(clock() + timedelta(hours=12)).isoformat(),
                trade={"decision": "LONG", "w3_trade_decision": {"decision": "LONG"}},
                execution_pin={"revision": revision, "profile": repo.profile_payload(revision)})

durations = {name: [] for name in ["admit", "entry", "exit", "roundtrip"]}
for n in range(45):
    if n == 5:
        calls.clear(); stats.clear(); writes.clear()
    name = "normal:" + str(n)
    data = value(name)
    began = time.perf_counter()
    repo.admit(data)
    admitted = time.perf_counter()
    asyncio.run(run_job(executor, repo, clock, name + ":entry"))
    entered = time.perf_counter()
    with repo.transaction() as db:
        groups.request_exit(db, name, clock().isoformat(), "BENCH_EXIT")
    asyncio.run(run_job(executor, repo, clock, name + ":exit"))
    ended = time.perf_counter()
    assert repo.require("executions", name)["group_state"] == "CLOSED"
    if n >= 5:
        for key, seconds in [("admit", admitted-began), ("entry", entered-admitted),
                             ("exit", ended-entered), ("roundtrip", ended-began)]:
            durations[key].append(seconds * 1000)

def summary(values):
    return dict(p50_ms=round(statistics.median(values), 4),
                p95_ms=round(sorted(values)[int(len(values)*.95)-1], 4))

out = dict(cycles=40, latency={k: summary(v) for k, v in durations.items()},
           transactions=dict(stats), write_transaction_latency=summary(writes),
           broker_calls=dict(calls))
concurrent = [value("concurrent:" + str(n), "T" + str(n)) for n in range(40)]
times = []
failures = []
def receive(data):
    began = time.perf_counter()
    try:
        repo.admit(data)
    except Exception as exc:
        failures.append(type(exc).__name__)
    times.append((time.perf_counter()-began)*1000)
with ThreadPoolExecutor(max_workers=4) as pool:
    list(pool.map(receive, concurrent))
out["concurrent_admit"] = dict(tasks=40, workers=4, errors=failures, **summary(times))
(base / "result.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
print(json.dumps(out))
