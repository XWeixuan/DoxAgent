"""Offline V2 worker stress. Runtime WAL, CDC, resident snapshots and one SDK callback lane."""

import asyncio
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from bench_trade_targets import stats

from doxagent.execution_wake import notify
from doxagent.trade_execution.order_control import terms
from doxagent.trade_execution.worker import run_worker
from doxagent.v2_read.outbox import SourceOutbox
from tests.test_target_entry import start
from tests.test_trade_execution_shared_equity import setup_shared


async def measure(path, keys, batches):
    setup = setup_shared(path)
    clock, repo, revision, executor, b = setup
    SourceOutbox(repo.journal.path, "runtime").migrate()
    b.symbols = {f"KEY{chr(65 + i)}": i + 20 for i in range(keys)}
    b.prices = {k: Decimal("100") for k in b.symbols}
    b.healthy = b.resident_account = b.account_stream_valid = True
    b.refresh_account = lambda: None
    # Real sync() and resident_snapshot() expose the same connection generation.
    snapshot = b.sync
    b.connection_generation = 1
    b.sync = b.resident_snapshot = lambda: dict(snapshot(), connection_generation=1)
    at = time.perf_counter
    decoder = ThreadPoolExecutor(max_workers=1)
    callbacks = []
    timers = {}

    previous_step = executor.step

    async def tracked(identity):
        if t := timers.get(identity):
            t.setdefault("first_step", at())
            t["steps"] = t.get("steps", 0) + int("sent" not in t)
        return await previous_step(identity)

    executor.step = tracked
    previous_commit = repo.commit_action

    def commit(job, *args, **kwargs):
        t = timers[job["id"]]
        t.setdefault("first_commit", at())
        t["attempted"] = t.get("attempted", 0) + 1
        return previous_commit(job, *args, **kwargs)

    repo.commit_action = commit
    old_unsent = repo.unsent

    def unsent(a, *args):
        t = timers[a["job_id"]]
        t["unsent"] = t.get("unsent", 0) + 1
        return old_unsent(a, *args)

    repo.unsent = unsent
    project = repo.apply_order

    def projected(account, event, **kwargs):
        changed = project(account, event, **kwargs)
        if event.get("status") == "Submitted":
            timers[order_job[event["order_id"]]]["echo"] = at()
        if event.get("status") == "Cancelled":
            timers[order_job[event["order_id"]]]["projected"] = at()
        return changed

    repo.apply_order = projected
    order_job = {}

    def emit(a, status):
        if status == "Cancelled":
            timers[a["job_id"]]["terminal"] = at()
        b.sink(
            "order",
            dict(
                terms(a),
                status=status,
                filled="0",
                perm_id=10000 + a["order_id"],
                source="status" if status == "Cancelled" else "open",
                connection_generation=1,
            ),
        )

        if status == "Cancelled":
            timers[a["job_id"]]["durable"] = at()

    def send(a):
        order_job[a["order_id"]] = a["job_id"]
        t = timers[a["job_id"]]
        assert "sent" not in t
        t["sent"] = at()
        b.next_id = a["order_id"] + 1
        callbacks.append(decoder.submit(emit, a, "Submitted"))

    b.submit = send

    def cancel(a):
        t = timers[a["job_id"]]
        assert "cancel" not in t
        t["cancel"] = at()
        callbacks.append(decoder.submit(emit, a, "Cancelled"))

    b.cancel = cancel
    original = executor.release_target

    def release(identity):
        if identity in timers and identity in executor.targets:
            timers[identity].setdefault("closed", at())
        original(identity)

    executor.release_target = release
    worker = asyncio.create_task(run_worker(executor))

    async def wait(ids, field):
        deadline = at() + 8
        while not all(field in timers[i] for i in ids):
            if at() > deadline:
                for i in ids:
                    if field not in timers[i]:
                        j = repo.require("jobs", i)
                        print(
                            field,
                            i,
                            {k: j.get(k) for k in ("state", "error", "failures", "due_at")},
                            list(executor.targets.get(i, {})),
                            flush=True,
                        )
                raise TimeoutError(field)
            if worker.done():
                worker.result()
            await asyncio.sleep(0.002)

    try:
        for r in range(batches + 1):
            ids = []
            for symbol in b.symbols:
                identity = f"{r}-{symbol}"
                ids.append(identity + ":entry")
                timers[ids[-1]] = dict(start=at())
                await asyncio.to_thread(start, setup, identity, ticker=symbol)
                timers[ids[-1]]["admitted"] = at()
            notify(repo.journal, "executor")
            await wait(ids, "sent")
            if os.getenv("AWAIT_ECHO") == "1":
                await wait(ids, "echo")
                for i in ids:
                    live = [a for a in repo.attempts(i) if a["state"] != "NOT_SENT"]
                    assert len(live) == 1 and live[0]["state"] == "WORKING", (
                        i,
                        [(a["order_id"], a["state"], a.get("broker_status")) for a in live],
                    )
            before = at()
            clock.advance(35)
            notify(repo.journal, "executor")
            await wait(ids, "closed")
            for k in ids:
                timers[k]["deadline"] = before
            for f in callbacks:
                f.result()
            callbacks.clear()
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        decoder.shutdown()
    values = [t for k, t in timers.items() if not k.startswith("0-")]
    assert len(b.estimates) == keys * (batches + 1)
    assert len(values) == keys * batches
    for i in timers:
        j = repo.require("jobs", i)
        group = repo.require("executions", j["execution_id"])
        assert j["state"] == "DONE" and j["reason"] == "ENTRY_WINDOW_ENDED"
        assert group["entry_result"] == "FAILED" and group["group_state"] == "CLOSED"
        assert group["finish_reason"] == j["reason"] and not group["commitments"]
        assert sum(a["state"] == "SETTLED" for a in repo.attempts(i)) == 1
    result = dict(keys=keys, completed=len(values), await_echo=os.getenv("AWAIT_ECHO") == "1")
    for field in ("steps", "attempted", "unsent"):
        result[field] = sum(t.get(field, 0) for t in values)
    for label, first, last in (
        ("admit", "start", "admitted"),
        ("dispatch", "start", "first_step"),
        ("to_commit", "first_step", "first_commit"),
        ("until_send", "first_commit", "sent"),
        ("admission_to_api", "start", "sent"),
        ("cancel", "deadline", "cancel"),
        ("raw", "terminal", "durable"),
        ("until_projection", "terminal", "projected"),
        ("after_projection", "projected", "closed"),
        ("settle", "terminal", "closed"),
    ):
        result[label] = stats([(t[last] - t[first]) * 1000 for t in values])
    return result


async def main():
    os.environ["IBKR_DATA_SOURCES_JSON"] = "[]"
    for keys in map(int, sys.argv[2:]) if sys.argv[2:] else (1, 2, 4, 8):
        with tempfile.TemporaryDirectory() as path:
            n = (int(sys.argv[1]) + keys - 1) // keys
            print(json.dumps(await measure(Path(path), keys, n)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
