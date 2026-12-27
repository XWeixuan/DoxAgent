"""ANNX restricted quotes on one symbol, 7 normal entry jobs, one callback lane."""

import asyncio
import json
import os
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from decimal import Decimal as D
from pathlib import Path

from bench_trade_targets import stats

from doxagent.execution_wake import notify
from doxagent.trade_execution.order_control import terms
from doxagent.trade_execution.worker import run_worker
from doxagent.v2_read.outbox import SourceOutbox
from tests.test_target_entry import start
from tests.test_trade_execution_shared_equity import setup_shared

os.environ["IBKR_DATA_SOURCES_JSON"] = "[]"
now = time.perf_counter


async def test(path, cap):
    data = setup_shared(path)
    clock, repo, rev, ex, b = data
    SourceOutbox(repo.journal.path, "runtime").migrate()
    opts = repo.select_version(rev, 2, "offline")["options"]
    b.symbols = {"ANNX": 19, **{"KEY" + chr(65 + i): 20 + i for i in range(7)}}
    b.prices = {s: D("100") if s != "ANNX" else D("1.63") for s in b.symbols}
    b.healthy = b.resident_account = b.account_stream_valid = True
    b.refresh_account = lambda: None
    b.connection_generation = 1
    orig = b.sync
    calls = Counter()

    def snapshot():
        return dict(orig(), connection_generation=1)

    def sync():
        calls["sync"] += 1
        return snapshot()

    b.sync = sync
    b.resident_snapshot = snapshot
    decoder = ThreadPoolExecutor(max_workers=1)
    acks = []
    waits = []
    holds = []
    queue = []
    ordinary = {"Submitted": [], "Cancelled": []}
    to_cancel, to_durable = [], []
    deadline = 0.0
    lat = []
    events = []
    tx = repo.journal.transaction

    @contextmanager
    def timed(*a, **kw):
        t = now()
        with tx(*a, **kw) as db:
            z = now()
            w = kw.get("write", True)
            calls["writes" if w else "reads"] += 1
            if w:
                waits.append(1000 * (z - t))
            yield db
        if w:
            holds.append((now() - z) * 1000)

    repo.journal.transaction = timed
    started = {}
    sent = {}
    done = set()
    seen = set()

    def callback(t, a, status):
        queue.append((now() - t) * 1000)
        if a["contract"]["symbol"] != "ANNX":
            ordinary[status].append(queue[-1])
        h = now()
        v = dict(
            terms(a),
            status=status,
            filled="0",
            connection_generation=1,
            perm_id=10000 + a["order_id"],
            source="status" if status == "Cancelled" else "open",
        )
        b.sink("order", v)
        if status == "Cancelled" and a["contract"]["symbol"] != "ANNX":
            to_durable.append((now() - deadline) * 1000)
        if cap and a["contract"]["symbol"] == "ANNX" and status == "Submitted":
            b.sink(
                "error",
                dict(
                    order_id=a["order_id"],
                    client_id=a["client_id"],
                    code=2161,
                    message="price of your Limit Order to 2.57 or a more aggressive price",
                ),
            )
            b.sink(
                "order",
                dict(v, source="status", price_cap=2.57, why_held="", received_at=time.time()),
            )
        events.append((now() - h) * 1000)

    def send(a):
        s = a["contract"]["symbol"]
        t = now()
        k = a["job_id"]
        if s != "ANNX" and k not in seen:
            lat.append((t - started[k]) * 1000)
        seen.add(k)
        calls[
            ("annx_" if s == "ANNX" else "normal_") + ("modify" if a["order_id"] in sent else "new")
        ] += 1
        sent[a["order_id"]] = a
        b.next_id = max(b.next_id, a["order_id"] + 1)
        acks.append(decoder.submit(callback, t, a, "Submitted"))

    def cancel(a):
        if a["contract"]["symbol"] != "ANNX":
            to_cancel.append((now() - deadline) * 1000)
        calls["annx_cancel" if a["contract"]["symbol"] == "ANNX" else "normal_cancel"] += 1
        acks.append(decoder.submit(callback, now(), a, "Cancelled"))

    b.submit = send
    b.cancel = cancel
    release = ex.release_target

    def close(j):
        if j in ex.targets:
            done.add(j)
        release(j)

    ex.release_target = close
    work = asyncio.create_task(run_worker(ex))

    async def until(pred):
        end = now() + 8
        while not pred():
            if now() > end:
                raise RuntimeError("timeout", len(done), dict(calls), len(seen), len(started))
            if work.done():
                work.result()
            await asyncio.sleep(0.003)

    async def writer():
        while True:
            await asyncio.sleep(0.05)
            await asyncio.to_thread(repo.journal.set, "mixed", "neighbor", 1)

    other = asyncio.create_task(writer())
    try:
        for r in range(int(os.environ.get("MIX_BATCHES", "3"))):
            ids = []
            for s in b.symbols:
                name = str(r) + "-" + s
                k = name + ":entry"
                ids.append(k)
                started[k] = now()
                await asyncio.to_thread(
                    start, data, name, "SHORT" if s == "ANNX" else "LONG", s, opts
                )
                if len(ids) == 1:

                    def slow(c, i, **kw):
                        calls["annx_preview" if c["symbol"] == "ANNX" else "normal_preview"] += 1
                        if c["symbol"] == "ANNX":
                            time.sleep(0.6)
                        return dict(
                            status="VALIDATED",
                            rows=[
                                dict(
                                    initial_margin_change="500",
                                    maintenance_margin_change="400",
                                    equity_with_loan_change="-1",
                                )
                            ],
                        )

                    b.what_if = slow
                    notify(repo.journal, "executor")
            notify(repo.journal, "executor")
            await until(lambda ids=ids: all(k in seen for k in ids))
            await until(
                lambda ids=ids: all(
                    repo.require("attempts", a["id"]).get("confirmed")
                    for a in sent.values()
                    if a["job_id"] in ids
                )
            )
            await until(lambda: ex.cursor >= repo.event_heads.get("DU_TEST", 0))
            for i in range(8):
                clock.advance(2)
                b.prices["ANNX"] = D("1.63") + D(".01") * (i % 5)
                notify(repo.journal, "executor")
                await asyncio.sleep(0.09)
            deadline = now()
            clock.advance(20)
            notify(repo.journal, "executor")
            await until(lambda ids=ids: all(k in done for k in ids))
            for f in acks:
                f.result()
            for k in ids:
                assert not [
                    a for a in repo.attempts(k) if a["state"] not in ("NOT_SENT", "SETTLED")
                ], k
    finally:
        work.cancel()
        other.cancel()
        await asyncio.gather(work, other, return_exceptions=True)
        decoder.shutdown()
    print(
        json.dumps(
            dict(
                cap=cap,
                normal=len(lat),
                normal_ms=stats(lat),
                callback_ms=stats(events),
                queue_ms=stats(queue),
                ordinary_ack=stats(ordinary["Submitted"]),
                ordinary_cancel=stats(ordinary["Cancelled"]),
                deadline_to_cancel=stats(to_cancel),
                deadline_to_durable=stats(to_durable),
                wait_ms=stats(waits),
                hold_ms=stats(holds),
                pending=repo.event_heads.get("DU_TEST", 0) - ex.cursor,
                calls=calls,
            )
        ),
        flush=True,
    )


if __name__ == "__main__":
    for cap in (False, True):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            asyncio.run(test(Path(d), cap))
