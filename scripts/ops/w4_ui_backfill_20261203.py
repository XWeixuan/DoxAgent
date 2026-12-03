"""One bounded repair of W4 display evidence; no Runtime/business writes.

Pause the Projector during --apply. Only the last 2,000 source Case headers are
eligible (maximum 500 W4 Cases); existing retained Case identities are required.
Use the normal revision-aware ReadStore ingest, never replay business effects.
"""
import argparse
import json
import os
import sqlite3
from collections import Counter
from pathlib import Path

from doxagent.v2_read.graph import project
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
    source.set_progress_handler(lambda: 1, 2_000_000)
    fields = ("w4_status", "w4_result", "w4_exemption", "w4_error")
    rows = source.execute(
        "SELECT case_id,ticker," + ",".join("json_extract(payload_json,'$." + key + "')" for key in fields)
        + " FROM runtime_v2_cases WHERE rowid>coalesce((SELECT max(rowid) FROM runtime_v2_cases),0)-2000"
        + " AND json_extract(payload_json,'$.w4_status') IS NOT NULL LIMIT 501"
    ).fetchall()
    source.close()
    assert len(rows) <= 500, "bounded display repair exceeded 500 Cases"
    codec = NativeContent(path)
    selected, skipped = [], []
    for identity, ticker, *values in rows:
        native = store.get("native:runtime_v2_cases", ticker, identity)
        summary = store.get("case", ticker, identity)
        if not native or not summary:
            skipped.append(identity)
            continue
        patch = dict(zip(fields, values))
        for key in ("w4_result", "w4_exemption"):
            if patch[key]:
                patch[key] = codec.decode(json.loads(patch[key]))
        updated = {**native, **patch, "frozen_inputs": {**native.get("frozen_inputs", {}), "w4_enabled": True}}
        selected.append((ticker, identity, native, updated, summary))
    if args.apply:
        args.backup.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive create prevents an accidental rerun from erasing the receipt.
        with args.backup.open("x", encoding="utf-8") as out:
            os.chmod(args.backup, 0o600)
            json.dump([dict(ticker=t, case_id=i, native=n) for t, i, n, _, _ in selected], out)
        for ticker, identity, _, updated, summary in selected:
            record = dict(kind="native:runtime_v2_cases", ticker=ticker, id=identity, data=updated)
            records, counts = project(store, ticker, summary, [record])
            store.ingest("w4-display-20261203", identity, [record, *records], contributions=counts)
    print(json.dumps(dict(applied=args.apply, selected=len(selected), missing_retained=len(skipped),
                          statuses=dict(Counter(n[3]["w4_status"] for n in selected)))))


if __name__ == "__main__":
    main()
