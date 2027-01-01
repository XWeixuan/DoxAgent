"""Full-universe acceptance over immutable receipts, without any broker requests."""

import argparse
import csv
import json
import statistics
import tracemalloc
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from doxagent.nwd.liquidity import LiquidityReader
from doxagent.nwd.liquidity_batch import build, publish
from doxagent.nwd.liquidity_collect import atomic


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run", required=True)
    p.add_argument("--root", required=True)
    p.add_argument("--universe", required=True)
    p.add_argument("--legacy", required=True)
    p.add_argument("--monday", default="2027-01-04")
    args = p.parse_args()
    root, run = Path(args.root), Path(args.run)
    universe = json.loads(Path(args.universe).read_text())
    symbols = {r["symbol"] for r in universe["securities"]}
    legacy = {r["ticker"]: r for r in json.loads(Path(args.legacy).read_text())}
    receipts = {
        d["symbol"]: d
        for d in (json.loads(f.read_text()) for f in (run / "receipts").glob("*.json"))
    }
    assert set(receipts) == symbols and len(symbols) == 5159
    monday = datetime.fromisoformat(args.monday).date()
    snapshot = build(root, run, universe, monday)
    publish(root, snapshot)
    counts = Counter(r["status"] for r in snapshot["rows"].values())
    for symbol, row in snapshot["rows"].items():
        response = receipts[symbol].get("response")
        if response:
            assert response["what_to_show"] == "TRADES"
            assert response["use_rth"] is True and response["bar_size"] == "1 day"
            assert response["con_id"] == receipts[symbol]["contract"]["con_id"]
        if row["reasons"] == ["CONTRACT_COLLISION"]:
            continue
        dollars = row.get("dollars20", [])
        if len(dollars) == 20 and all(v is not None for v in dollars):
            assert sum(Decimal(v) < 100000 for v in dollars) == row["low_days"]
        price = Decimal(row["prev_close"]) if row["prev_close"] else None
        a = price is not None and price <= Decimal(".10")
        b = (
            price is not None
            and price < 1
            and row["low_days"] is not None
            and row["low_days"] >= 15
        )
        assert (row["status"] == "BLOCK") == (a or b)
    tracemalloc.start()
    reader = LiquidityReader(root, universe["version"], symbols=symbols)
    reader.reload()
    resident, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    active = datetime.fromisoformat(snapshot["effective_from"])
    for symbol, row in snapshot["rows"].items():
        got = reader.lookup(symbol, active, active)
        assert got["status"] == row["status"] and got["version"] == snapshot["version"]
    before = active - timedelta(seconds=1)
    assert reader.lookup("AAPL", before, before)["reasons"] == ["NOT_EFFECTIVE_YET"]
    expiry = active + timedelta(days=14)
    assert reader.lookup("AAPL", expiry, expiry)["reasons"] == ["SNAPSHOT_EXPIRED"]
    # Actual files and actual reader, with simulated boundary time, never a host clock change.
    switch_root = root / "switch-test" / snapshot["version"]
    old = build(switch_root, run, universe, monday - timedelta(days=7))
    publish(switch_root, old)
    switch = LiquidityReader(switch_root, universe["version"], symbols=symbols)
    switch.reload()
    assert switch.lookup("AAPL", before, before)["version"] == old["version"]
    publish(switch_root, snapshot)
    switch.reload()
    assert switch.lookup("AAPL", before, before)["version"] == old["version"]
    assert switch.lookup("AAPL", active, active)["version"] == snapshot["version"]
    previous = switch._tables
    original = (switch_root / "index.json").read_bytes()
    index = json.loads(original)
    index["versions"][0]["sha256"] = "invalid"
    atomic(switch_root / "index.json", index)
    try:
        switch.reload()
        raise AssertionError("corrupt snapshot accepted")
    except ValueError:
        pass
    assert switch._tables is previous
    (switch_root / "index.json").write_bytes(original)
    rows = []
    attempts = []
    for symbol, row in snapshot["rows"].items():
        r = receipts[symbol]
        v = [Decimal(x) for x in row.get("dollars20", []) if x is not None]
        rows.append(
            dict(
                ticker=symbol,
                exchange=r["exchange"],
                primary_exchange=r.get("contract", {}).get("primary_exchange"),
                con_id=row["con_id"],
                status=row["status"],
                reasons="|".join(row["reasons"]),
                prev_close=row["prev_close"],
                low_days=row["low_days"],
                valid_days=row["valid_days"],
                median_dollars=str(statistics.median(v)) if v else None,
                returned_bars=len(r.get("response", {}).get("bars", [])),
                error=r.get("error"),
                warnings="|".join(str(x["code"]) for x in r.get("warnings", [])),
                previous_study_blocked=symbol in legacy,
            )
        )
        attempts.extend([*r.get("attempts", []), r])
    for name, data in [
        ("universe.csv", rows),
        ("legacy24.csv", [r for r in rows if r["previous_study_blocked"]]),
    ]:
        with (root / name).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=rows[0].keys())
            w.writeheader()
            w.writerows(data)
    first = min(datetime.fromisoformat(r["received_at"]) for r in attempts)
    last = max(
        datetime.fromisoformat(r["received_at"]) + timedelta(seconds=r.get("seconds", 0))
        for r in attempts
    )
    inferred = [r for r in attempts if "contract_requests" not in r]
    assert all(r.get("response") and "." not in r["symbol"] for r in inferred)
    errors = Counter(r.get("error", "") for r in receipts.values() if r.get("error"))
    low = [r for r in rows if r["prev_close"] and Decimal(r["prev_close"]) < 1]
    result = dict(
        checks="PASS",
        total=len(rows),
        counts=dict(counts),
        version=snapshot["version"],
        asof=snapshot["days"][-1],
        days=snapshot["days"],
        effective_from=snapshot["effective_from"],
        returned_history=sum(r["returned_bars"] > 0 for r in rows),
        complete_20=sum(r["valid_days"] == 20 for r in rows),
        prev_close_available=sum(r["prev_close"] is not None for r in rows),
        low_price_known=len(low),
        low_price_unknown=sum(r["status"] == "UNKNOWN" for r in low),
        legacy24=Counter(r["status"] for r in rows if r["previous_study_blocked"]),
        contract_requests=sum(r.get("contract_requests", 1) for r in attempts),
        history_requests=sum(r.get("history_requests", 1) for r in attempts),
        inferred_success_rows=len(inferred),
        error_counts=errors,
        warning_2188_stocks=sum(bool(r["warnings"]) for r in rows),
        first_received=first.isoformat(),
        last_received=last.isoformat(),
        wall_seconds=(last - first).total_seconds(),
        runtime_bytes=(root / "versions" / (snapshot["version"] + ".tsv")).stat().st_size,
        memory_current_bytes=resident,
        memory_peak_bytes=peak,
        scope=(
            "All 5159 real securities. Boundary clocks simulated only in isolated acceptance files."
        ),
    )
    atomic(root / "validation.json", result)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
