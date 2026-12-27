"""Offline delivery -> ledger -> broker boundary. No sockets, no configured DB."""

import asyncio
import json
import math
import os
import sys
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path

from doxagent import w3_timing
from doxagent.trade_execution.intake import ExecutionIntake
from doxagent.v2_read.outbox import SourceOutbox
from tests.test_trade_execution_shared_equity import setup_shared

stamp = time.perf_counter_ns


def stats(values):
    s = sorted(values)
    return [round(s[math.ceil(p * len(s)) - 1], 3) for p in (0.5, 0.95, 1)] if s else []


async def run(path, count, version):
    clock, repo, revision, executor, b = setup_shared(path)
    journal = repo.journal
    intake = ExecutionIntake(journal)
    outbox = SourceOutbox(journal.path, "runtime")
    outbox.migrate()
    profile = repo.profile_payload(revision)
    b.mode = "unfilled"
    b.healthy = True
    b.resident_account = True
    b.account_stream_valid = True
    b.connection_generation = 1
    sync = b.sync
    calls = Counter()
    trace = {}
    times = {
        k: []
        for k in (
            "submit_hold",
            "submit_wait",
            "after_read_writes",
            "p0",
            "first_quote",
            "quote_age",
            "preview_to_send",
            "p1",
            "delivery",
            "held",
            "wait",
            "gate",
            "begin",
            "connect",
            "commit",
            "tx",
            "cdc",
            "cpu",
            "wal",
        )
    }

    def snapshot():
        calls["sync"] += 1
        return dict(sync(), connection_generation=1)

    b.sync = snapshot
    b.resident_snapshot = lambda: dict(sync(), connection_generation=1)
    original = journal.transaction

    span = w3_timing.span
    sections = {
        "journal.gate": "gate",
        "journal.sqlite_begin": "begin",
        "journal.connect": "connect",
        "journal.commit": "commit",
    }

    @contextmanager
    def segment(name, *args, **kw):
        with span(name, *args, **kw):
            field = sections.get(name)
            if not field or "send" in trace:
                yield
                return
            t = stamp()
            yield
            times[field].append((stamp() - t) / 1e6)

    @contextmanager
    def measure(*args, **kw):
        before = stamp()
        during = "send" not in trace
        with original(*args, **kw) as db:
            begin = stamp()
            yield db
        if during and kw.get("write", True):
            trace["writes"] += 1
            times["held"].append((stamp() - begin) / 1e6)
            if "quote" in trace:
                times["submit_hold"].append(times["held"][-1])
                times["submit_wait"].append((begin - before) / 1e6)
            times["wait"].append((begin - before) / 1e6)

    quote = b.quote

    def read(*a, **kw):
        trace["quote"] = stamp()
        trace.setdefault("initial_quote", trace["quote"])
        trace["read_tx"] = trace["writes"]
        record = quote(*a, **kw)
        trace["ask_received_at"] = record["ask_received_at"]
        return record

    b.quote = read

    def send(a):
        trace["send"] = stamp()
        trace["age"] = (time.time() - trace["ask_received_at"]) * 1000
        trace["at_send"] = trace["quote"]
        trace["tx"] = trace["writes"]
        trace["after_read"] = trace["tx"] - trace["read_tx"]
        b.next_id = a["order_id"] + 1
        b.sent.append(a)

    b.submit = send

    def preview(c, n, **kwargs):
        trace["preview"] = stamp()
        calls["estimate"] += 1
        return dict(
            status="VALIDATED",
            rows=[
                dict(
                    initial_margin_change="500",
                    maintenance_margin_change="380",
                    equity_with_loan_change="-2",
                )
            ],
        )

    b.what_if = preview
    w3_timing.span = segment
    journal.transaction = measure
    for idx in range(count + 1):
        if idx == 1:
            calls.clear()
            for lst in times.values():
                lst.clear()
        identity = f"trial-{idx}"
        trace.clear()
        trace["writes"] = 0
        intent = dict(
            intent_id=identity,
            ticker="MU",
            status="READY",
            released_at=clock().isoformat(),
            expires_at=(clock() + timedelta(hours=1)).isoformat(),
            trade=dict(decision="LONG"),
            execution_pin=dict(revision=revision, profile=profile),
            execution_version=version,
        )
        h = outbox.head()
        seq = Path(str(journal.path) + "-wal")
        last = seq.stat().st_size if seq.exists() else 0
        cpu = time.process_time_ns()
        start = stamp()
        journal.set("trade_intents", identity, intent)
        assert await intake.deliver_local(journal, intent)
        delivery = stamp()
        await executor.step(identity + ":entry")
        if "send" not in trace:
            raise RuntimeError(repo.require("jobs", identity + ":entry"))
        times["cpu"].append((time.process_time_ns() - cpu) / 1e6)
        times["p0"].append((trace["send"] - trace["at_send"]) / 1e6)
        times["p1"].append((trace["send"] - start) / 1e6)
        times["first_quote"].append((trace["send"] - trace["initial_quote"]) / 1e6)
        times["preview_to_send"].append((trace["send"] - trace["preview"]) / 1e6)
        times["quote_age"].append(trace["age"])
        times["delivery"].append((delivery - start) / 1e6)
        times["tx"].append(trace["tx"])
        times["after_read_writes"].append(trace["after_read"])
        times["wal"].append(max(0, seq.stat().st_size - last) if seq.exists() else 0)
        times["cdc"].append(outbox.head() - h)
        # End synthetic ownership outside the measured interval. Keep all history.
        with repo.transaction() as db:
            db.execute(
                "UPDATE te_attempts SET state='SETTLED',"
                "payload=json_set(payload,'$.state','SETTLED') "
                "WHERE job_id=?",
                (identity + ":entry",),
            )
            db.execute(
                "UPDATE te_jobs SET state='DONE',payload=json_set(payload,'$.state','DONE') "
                "WHERE execution_id=?",
                (identity,),
            )
            db.execute(
                "UPDATE te_executions SET payload=json_set(payload,'$.group_state','CLOSED') "
                "WHERE id=?",
                (identity,),
            )
        if hasattr(executor, "release_target"):
            executor.release_target(identity + ":entry")
        executor.drain_events()
    executor.close()
    journal.transaction = original
    w3_timing.span = span
    rss = None
    if sys.platform.startswith("linux"):
        import resource

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return dict(
        peak_kib=rss,
        version=version,
        completed=count,
        requests=dict(calls),
        **{k: stats(v) for k, v in times.items() if v},
    )


async def main():
    for i in range(int(os.environ.get("ROUNDS", "3"))):
        versions = [int(x) for x in os.environ.get("VERSIONS", "1,2").split(",")]
        for v in versions if i % 2 == 0 else versions[::-1]:
            with tempfile.TemporaryDirectory() as path:
                print(json.dumps(await run(Path(path), int(sys.argv[1]), v)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
