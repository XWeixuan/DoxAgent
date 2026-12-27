"""Network-free measured hold, withdrawal, observation and replacement on real worker/CDC."""

import asyncio
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bench_trade_targets import stats

from doxagent.execution_wake import notify
from doxagent.trade_execution.order_control import terms
from doxagent.trade_execution.worker import run_worker
from doxagent.v2_read.outbox import SourceOutbox
from tests.test_target_entry import book, start
from tests.test_trade_execution_shared_equity import setup_shared


async def run(path, count, delay, mixed):
    setup = setup_shared(path)
    clock, repo, revision, ex, b = setup
    clock.value = clock().replace(hour=11)
    SourceOutbox(repo.journal.path, "runtime").migrate()
    opts = repo.select_version(revision, 2, "gap measurement")["options"]
    b.healthy = b.resident_account = b.account_stream_valid = True
    b.connection_generation = 1
    snapshot = b.sync
    b.sync = b.resident_snapshot = lambda: dict(snapshot(), connection_generation=1)
    b.refresh_account = lambda: None
    b.market_rules = lambda c: [dict(low_edge=0, increment=".0001")]
    decoder = ThreadPoolExecutor(max_workers=1)
    loop = asyncio.get_running_loop()
    now = time.perf_counter
    writes = []
    q = {}
    callbacks = {}
    b.subscribe_quote = lambda *a: None
    b.release_quote = lambda c, owner: callbacks.pop(owner, None)
    b.quote_snapshot = lambda c: q.copy()

    def listen(c, owner, callback, quota):
        assert quota == 2
        callbacks[owner] = callback

    b.listen = listen

    def tick(ask):
        q.update(book(".65", ask, time.time()))
        for cb in tuple(callbacks.values()):
            cb(q)

    def emit(a, state):
        received = time.time()
        if state == "Cancelled" and "first_cancel" in trace and "terminal" not in trace:
            trace["terminal"] = now()
            loop.call_soon_threadsafe(loop.call_later, delay, tick, ".97")
        b.sink(
            "order",
            dict(
                terms(a),
                status=state,
                filled="0",
                perm_id=1000 + a["order_id"],
                source="open" if state == "Submitted" else "status",
                connection_generation=1,
                received_at=received,
            ),
        )

    def send(a):
        b.sent.append(a)
        b.next_id = a["order_id"] + 1
        if "first_cancel" in trace:
            assert a["order_id"] != trace["id"] and "replacement" not in trace
            trace["replacement"] = now()
        else:
            trace["id"] = a["order_id"]
        futures.append(decoder.submit(emit, a, "Submitted"))

    b.submit = send

    def cancel(a):
        trace.setdefault("first_cancel", now())
        b.cancels.append(a)
        futures.append(decoder.submit(emit, a, "Cancelled"))

    b.cancels = []
    b.cancel = cancel
    apply = repo.apply_order

    def project(account, event, **kw):
        result = apply(account, event, **kw)
        if event["status"] == "Submitted":
            trace["ack" if event["order_id"] == trace["id"] else "working"] = now()
        return result

    repo.apply_order = project
    worker = asyncio.create_task(run_worker(ex))

    async def neighbor():
        i = 0
        while True:
            await asyncio.sleep(0.05)
            start_write = now()
            await asyncio.to_thread(repo.journal.set, "qa_neighbor", "same_key", i)
            writes.append((now() - start_write) * 1000)
            i += 1

    other = asyncio.create_task(neighbor()) if mixed else None
    results = []

    async def wait(test):
        until = now() + 6
        while not test():
            if now() > until:
                raise TimeoutError(
                    (
                        trace,
                        repo.require("jobs", jid).get("error"),
                        ex.targets.get(jid, {}).get("observe_after"),
                        q,
                    )
                )
            if worker.done():
                worker.result()
            if other and other.done():
                other.result()
            await asyncio.sleep(0.001)

    try:
        for i in range(count + 1):
            trace = {}
            futures = []
            name = f"observe-{i}"
            jid = name + ":entry"
            tick(".98")
            await asyncio.to_thread(start, setup, name, side="SHORT", options=opts)
            notify(repo.journal, "executor")
            await wait(lambda trace=trace: "ack" in trace)
            tick(".9140")
            await wait(lambda jid=jid: ex.targets[jid].get("masked_since"))
            clock.advance(8.1)
            trace["trigger"] = now()
            notify(repo.journal, "executor")
            await wait(lambda trace=trace: "working" in trace)
            clock.advance(27)
            notify(repo.journal, "executor")
            await wait(lambda jid=jid: jid not in ex.targets)
            for f in futures:
                f.result()
            assert len(b.estimates) == i + 1 and len(b.sent) == len(b.cancels) == 2 * (i + 1)
            assert repo.require("jobs", jid)["state"] == "DONE"
            assert sum(a["state"] == "SETTLED" for a in repo.attempts(jid)) == 2
            if i:
                results.append(trace)
    finally:
        tasks = [worker] + ([other] if other else [])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        decoder.shutdown()
    result = dict(
        n=count,
        quote_delay_ms=delay * 1000,
        neighbor_writes=len(writes),
        neighbor=stats(writes) if writes else [],
    )
    for key, a, z in (
        ("D_W", "trigger", "working"),
        ("C_N", "terminal", "replacement"),
        ("C_W", "terminal", "working"),
        ("D_cancel", "trigger", "first_cancel"),
    ):
        result[key] = stats([(v[z] - v[a]) * 1000 for v in results])
    return result


if __name__ == "__main__":
    os.environ["IBKR_DATA_SOURCES_JSON"] = "[]"
    with tempfile.TemporaryDirectory() as path:
        print(
            json.dumps(
                asyncio.run(
                    run(Path(path), int(sys.argv[1]), float(sys.argv[2]) / 1000, int(sys.argv[3]))
                )
            )
        )
