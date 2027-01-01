"""Reproducible offline replay and mixed-loop benchmark, without broker calls."""

import argparse
import asyncio
import json
import sqlite3
import statistics
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from doxagent.nwd.liquidity import LiquidityReader, features
from doxagent.nwd.liquidity_batch import sessions
from doxagent.nwd.liquidity_collect import atomic


def quantiles(values):
    s = sorted(values)
    return dict(
        n=len(s),
        median_ms=statistics.median(s) * 1000,
        p95_ms=s[int((len(s) - 1) * 0.95)] * 1000,
        p99_ms=s[int((len(s) - 1) * 0.99)] * 1000,
        max_ms=max(s) * 1000,
    )


def pending(root):
    db = sqlite3.connect(root / "pending.sqlite")
    db.execute(
        "create table runtime_values(namespace text,key text,payload text,"
        "primary key(namespace,key))"
    )
    rows = {}
    for size in (1000, 10000, 100000, 300000):
        db.executemany(
            "insert or ignore into runtime_values values('nwd_cases',?,?)",
            ((str(i), '{"status":"NO_TRADE","ack_pending":false}') for i in range(size)),
        )
        db.execute("insert or ignore into runtime_values values('nwd_pending','active','{}')")
        db.commit()
        old = (
            "SELECT key FROM runtime_values WHERE namespace='nwd_cases' AND "
            "json_extract(payload,'$.status') IN ('W4N_PENDING','W4N_RUNNING',"
            "'W3_PENDING','W3_RUNNING') "
            "UNION ALL SELECT key FROM runtime_values WHERE namespace='nwd_cases' "
            "AND json_extract(payload,'$.ack_pending')=1 ORDER BY key LIMIT 128"
        )
        new = "SELECT key FROM runtime_values WHERE namespace='nwd_pending' ORDER BY key LIMIT 128"
        result = {}
        for name, sql in (("previous", old), ("queue", new)):
            values = []
            for _ in range(30):
                t = time.perf_counter()
                db.execute(sql).fetchall()
                values.append(time.perf_counter() - t)
            result[name] = quantiles(values)
        rows[size] = result
    db.close()
    return rows


async def mixed(root):
    # Real 5,159 row parsing and immutable replacement competes with a 1 ms loop.
    import hashlib

    from doxagent.nwd.liquidity import RULE
    from doxagent.nwd.liquidity_batch import write_runtime

    n = datetime(2027, 1, 5, tzinfo=UTC)
    d = dict(
        rule=RULE,
        universe="bench",
        version="v",
        days=sessions(n.date().replace(day=4)),
        built_at="2027-01-02T00:00:00+00:00",
        effective_from="2027-01-04T00:00:00-05:00",
        valid_until="2027-01-18T00:00:00-05:00",
        rows={
            str(i): dict(
                status="BLOCK" if i % 10 == 0 else "PASS",
                reasons=["B"] if i % 10 == 0 else [],
                prev_close=".8",
                low_days=15,
                valid_days=20,
                con_id=i,
                source_status="CURRENT",
            )
            for i in range(5159)
        },
    )
    write_runtime(root / "versions" / "v.tsv", d)
    index = dict(
        versions=[
            dict(
                file="v.tsv",
                sha256=hashlib.sha256((root / "versions/v.tsv").read_bytes()).hexdigest(),
            )
        ]
    )
    atomic(root / "index.json", index)
    reader = LiquidityReader(root, "bench")
    reader.reload()
    results = []
    for enabled in (False, True, False, True):
        lag, lookup, switches = [], [], []

        async def tick(lag=lag, lookup=lookup, enabled=enabled):
            for _ in range(1800):
                t = time.perf_counter()
                await asyncio.sleep(0.001)
                lag.append(max(0, time.perf_counter() - t - 0.001))
                t = time.perf_counter()
                if enabled:
                    reader.lookup("1", n, n)
                lookup.append(time.perf_counter() - t)

        async def load(enabled=enabled, switches=switches):
            for _ in range(30):
                if enabled:

                    def run():
                        reader._index = None
                        t = time.perf_counter()
                        reader.reload()
                        switches.append(time.perf_counter() - t)

                    await asyncio.to_thread(run)
                await asyncio.sleep(0.03)

        await asyncio.gather(tick(), load())
        results.append(
            dict(
                enabled=enabled,
                loop_lag=quantiles(lag),
                lookup=quantiles(lookup),
                reload=quantiles(switches) if switches else None,
            )
        )
    return results


def replay(source):
    import csv

    root = Path(source)
    daily = {}
    for f in (root / "daily").glob("*.json"):
        d = json.loads(f.read_text())
        daily[d["query"]["ticker"]] = d.get("response", {}).get("bars", [])
    cases = list(csv.DictReader((root / "cases.csv").open(encoding="utf-8-sig")))
    rows = []
    for c in cases:
        import datetime as dt

        day = dt.date.fromisoformat(c["day"])
        monday = day - dt.timedelta(days=day.weekday())
        days = sessions(monday)
        r = features(daily.get(c["ticker"], []), days)
        rows.append(
            dict(
                case_id=c["case_id"],
                ticker=c["ticker"],
                day=c["day"],
                actual_w3_complete=c["status"] in ("NO_TRADE", "INTENT_RECORDED"),
                **r,
            )
        )
    return rows


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--output", required=True)
    p.add_argument("--source")
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        result = dict(pending=pending(root), mixed_loop=asyncio.run(mixed(root)))
    if args.source:
        result["case_replay"] = replay(args.source)
    atomic(args.output, result)
    print(json.dumps({k: v for k, v in result.items() if k != "case_replay"}))


if __name__ == "__main__":
    main()
