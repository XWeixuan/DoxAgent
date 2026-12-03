"""One-time W4 filter/KPI repair, bounded to the W4 rollout date and indexed tickers.
Pause Projector during --apply. Read only small source fields; batch 128 retained
Cases through normal ReadStore revisions. No Runtime, model or business writes.
"""
import argparse
import json
import os
import sqlite3
from collections import Counter
from pathlib import Path

from doxagent.v2_read.decision_metrics import w4_projection
from doxagent.v2_read.native_content import NativeContent
from doxagent.v2_read.repository import ReadStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--backup", type=Path)
    args = parser.parse_args()
    if args.apply and not args.backup:
        parser.error("--apply requires --backup")
    store = ReadStore(os.environ["DOXAGENT_V2_READ_SQLITE_PATH"])
    path = Path("/data/runtime/runtime.sqlite3")
    source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    source.execute("pragma query_only=ON")
    fields = ("w4_status", "w4_result", "w4_exemption", "w4_error")
    rows = []
    tickers = [r[0] for r in source.execute("SELECT DISTINCT ticker FROM runtime_v2_cases")]
    for ticker in tickers:
        rows.extend(source.execute(
            "SELECT case_id,ticker," + ",".join("json_extract(payload_json,'$." + key + "')" for key in fields)
            + " FROM runtime_v2_cases INDEXED BY idx_runtime_v2_cases_ticker_date"
            + " WHERE ticker=? AND trading_date>='2026-12-02' AND created_at>='2026-12-02T22:15:23'"
            + " AND json_extract(payload_json,'$.w4_status') IS NOT NULL", (ticker,)).fetchall())
    source.close()
    codec = NativeContent(path)
    selected, missing = [], []
    for identity, ticker, *values in rows:
        native = store.get("native:runtime_v2_cases", ticker, identity)
        summary = store.get("case", ticker, identity)
        if not native or not summary:
            missing.append(identity)
            continue
        patch = dict(zip(fields, values))
        for key in ("w4_result", "w4_exemption"):
            if patch[key]:
                patch[key] = codec.decode(json.loads(patch[key]))
        selected.append((ticker, identity, native, {**native, **patch}, summary))
    batches = 0
    if args.apply:
        args.backup.parent.mkdir(parents=True, exist_ok=True)
        with args.backup.open("x", encoding="utf-8") as out:
            os.chmod(args.backup, 0o600)
            json.dump([dict(ticker=t, case_id=i, native=n, summary=s) for t,i,n,_,s in selected], out)
        for start in range(0, len(selected), 128):
            records, contributions = [], []
            for ticker, identity, native, updated, summary in selected[start:start+128]:
                projected, counts = w4_projection(updated, summary, ticker)
                contributions.extend(counts)
                if updated != native:
                    records.append(dict(kind="native:runtime_v2_cases", ticker=ticker, id=identity, data=updated))
                records.append(dict(kind="case", ticker=ticker, id=identity, data=projected,
                    parent=summary["stream_item_id"], day=summary["semantic_day"], sort=summary["received_at"],
                    source_id=summary["source"]["source_id"], route=summary.get("resolved_route") or summary.get("initial_route")))
                graph = store.get("graph_case", ticker, identity) or {"nodes": []}
                records.extend(dict(kind="graph_member", ticker=ticker, id=identity+":"+node,
                    parent=node, day=summary["semantic_day"], sort=summary["received_at"], data=projected)
                    for node in graph["nodes"])
            store.ingest("w4-filter-metrics-20261203", "batch:"+selected[start][1], records, contributions=contributions)
            batches += 1
    print(json.dumps(dict(applied=args.apply, selected=len(selected), missing_retained=len(missing), batches=batches,
        statuses=dict(Counter(n[3]["w4_status"] for n in selected)))))


if __name__ == "__main__":
    main()
