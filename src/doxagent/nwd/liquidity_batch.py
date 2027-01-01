"""Weekly deterministic snapshots and CLI. All writes stay in the offline directory."""

import argparse
import hashlib
import json
import os
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .liquidity import NY, RULE, features
from .liquidity_collect import atomic, collect, parser


def sessions(monday):
    import exchange_calendars

    cal = exchange_calendars.get_calendar("XNYS")
    return [
        str(d.date())
        for d in cal.sessions_in_range(
            str(monday - timedelta(days=45)), str(monday - timedelta(days=1))
        )
    ][-20:]


def build(root, run, universe, monday, previous=None, built_at=None):
    """Store all identities, including explicit UNKNOWN. Never apply a coverage gate."""
    days = sessions(monday)
    rows, errors, contracts = {}, {}, {}
    previous = previous or {}
    built_at = built_at or datetime.now(UTC)
    for item in universe["securities"]:
        symbol = item["symbol"]
        key = hashlib.sha256(symbol.encode()).hexdigest()[:24]
        p = Path(run) / "receipts" / (key + ".json")
        if not p.exists():
            raise ValueError("INCOMPLETE_COLLECTION:" + symbol)
        receipt = json.loads(p.read_text()) if p.exists() else {}
        response = receipt.get("response", {})
        contract = receipt.get("contract", {})
        bars = response.get("bars", [])
        try:
            row = features(bars, days, detail=True)
        except ValueError as exc:
            row = dict(
                status="UNKNOWN", reasons=[str(exc)], valid_days=0, prev_close=None, low_days=None
            )
        row["con_id"] = contract.get("con_id")
        row["asof"] = days[-1]
        row["source_status"] = "CURRENT"
        if receipt.get("error") or not receipt:
            errors[symbol] = receipt.get("error", "MISSING_RECEIPT")
            row["reasons"] = row["reasons"] or ["DATA_ERROR"]
        old = previous.get("rows", {}).get(symbol, {})
        identity_ok = row["con_id"] and row["con_id"] == old.get("con_id")
        old_week = previous.get("effective_from")
        fresh_old = old_week and datetime.fromisoformat(old_week).date() == monday - timedelta(
            days=7
        )
        if (
            row["status"] == "UNKNOWN"
            and identity_ok
            and fresh_old
            and old.get("source_status") == "CURRENT"
        ):
            row = dict(
                old,
                source_status="STALE",
                expires_at=old.get("expires_at", previous["valid_until"]),
                source_version=old.get("source_version", previous["version"]),
            )
        if row["con_id"]:
            contracts.setdefault(row["con_id"], []).append(symbol)
        rows[symbol] = row
    for symbols in contracts.values():
        if len(symbols) > 1:
            for symbol in symbols:
                rows[symbol].update(status="UNKNOWN", reasons=["CONTRACT_COLLISION"])
    counts = {
        status: sum(r["status"] == status for r in rows.values())
        for status in ("BLOCK", "PASS", "UNKNOWN")
    }
    # Detect system failure using the most liquid sentinel. Per-symbol errors
    # and low-price gaps remain visible and do not invalidate the whole universe.
    sentinel = any(
        rows.get(s, {}).get("valid_days") == 20 for s in ("AAPL", "MSFT", "NVDA", "AMZN")
    )
    if not rows or not sentinel or not counts["PASS"]:
        raise ValueError("SYSTEMIC_DATA_FAILURE")
    low_gaps = [
        s
        for s, r in rows.items()
        if (r["status"] == "UNKNOWN" or r["source_status"] == "STALE")
        and (
            (r.get("prev_close") and float(r["prev_close"]) < 1)
            or previous.get("rows", {}).get(s, {}).get("status") == "BLOCK"
            or (
                previous.get("rows", {}).get(s, {}).get("prev_close")
                and float(previous["rows"][s]["prev_close"]) < 1
            )
        )
    ]
    summary = dict(
        counts,
        total=len(rows),
        errors=len(errors),
        low_price_or_previous_block_gaps=low_gaps,
        stale=sum(r["source_status"] == "STALE" for r in rows.values()),
    )
    effective = datetime.combine(monday, time.min, NY)
    payload = dict(
        rule=RULE,
        universe=universe["version"],
        days=days,
        built_at=built_at.isoformat(),
        effective_from=effective.isoformat(),
        valid_until=(effective + timedelta(days=14)).isoformat(),
        rows=rows,
        summary=summary,
    )
    payload["version"] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[
        :24
    ]
    root = Path(root)
    atomic(root / "versions" / (payload["version"] + ".json"), payload)
    atomic(root / "audit" / (payload["version"] + ".json"), dict(errors=errors, summary=summary))
    return payload


def publish(root, payload):
    root = Path(root)
    index = root / "index.json"
    previous = json.loads(index.read_text())["versions"] if index.exists() else []
    now = datetime.now(UTC)
    for entry in previous:
        old = full_snapshot(root, entry["file"])
        if old["effective_from"] == payload["effective_from"] and (
            datetime.fromisoformat(old["effective_from"]) <= now
        ):
            if old["version"] != payload["version"]:
                raise ValueError("WEEK_ALREADY_FROZEN")
            return
    name = payload["version"] + ".tsv"
    write_runtime(root / "versions" / name, payload)
    raw = (root / "versions" / name).read_bytes()
    entries = [dict(file=name, sha256=hashlib.sha256(raw).hexdigest())]
    for entry in previous:
        old = full_snapshot(root, entry["file"])
        if (
            old["effective_from"] != payload["effective_from"]
            and old["universe"] == payload["universe"]
        ):
            entries.append(entry)
    atomic(index, dict(versions=entries[:3]))


def full_snapshot(root, name):
    if Path(name).name != name:
        raise ValueError("SNAPSHOT_PATH")
    return json.loads((Path(root) / "versions" / Path(name).with_suffix(".json")).read_text())


def write_runtime(path, payload):
    """JSON header followed by symbol<TAB>JSON evidence rows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf8") as f:
        f.write(json.dumps({k: v for k, v in payload.items() if k != "rows"}) + "\n")
        for symbol, row in payload["rows"].items():
            value = {k: v for k, v in row.items() if k != "dollars20"}
            f.write(symbol + "\t" + json.dumps(value, separators=(",", ":")) + "\n")
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def prune(root):
    import shutil

    root = Path(root).resolve()
    runs = root / "runs"
    candidates = []
    for p in runs.iterdir():
        try:
            datetime.strptime(p.name, "%Y-%m-%d")
        except ValueError:
            continue
        if p.is_dir() and not p.is_symlink() and p.resolve().parent == runs:
            candidates.append(p)
    for p in sorted(candidates, reverse=True)[4:]:
        shutil.rmtree(p)
    keep = {Path(e["file"]).stem for e in json.loads((root / "index.json").read_text())["versions"]}
    versions = sorted(
        (root / "versions").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    for p in versions[52:]:
        if p.stem not in keep:
            for f in (p, p.with_suffix(".tsv"), root / "audit" / p.name):
                if f.exists() and not f.is_symlink():
                    f.unlink()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", default="/data/nwd/liquidity")
    p.add_argument(
        "--universe",
        default=os.environ.get("DOXAGENT_NWD_SECURITIES_PATH")
        or str(Path(__file__).with_name("securities.json")),
    )
    p.add_argument("--monday")
    p.add_argument("--retry", action="store_true")
    p.add_argument("--build-only", action="store_true")
    p.add_argument("--allow-weekday", action="store_true")
    args = p.parse_args()
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    if now.weekday() not in (5, 6) and not args.build_only and not args.allow_weekday:
        raise ValueError("WEEKEND_COLLECTION_ONLY")
    today = datetime.now(NY).date()
    monday = (
        datetime.fromisoformat(args.monday).date()
        if args.monday
        else today + timedelta(days=7 - today.weekday())
    )
    universe = json.loads(Path(args.universe).read_text())
    root = Path(args.root)
    run = root / "runs" / str(monday)
    prior_path = None
    if (root / "index.json").exists():
        for entry in json.loads((root / "index.json").read_text())["versions"]:
            d = full_snapshot(root, entry["file"])
            if d["universe"] == universe["version"] and datetime.fromisoformat(
                d["effective_from"]
            ).date() == monday - timedelta(days=7):
                prior_path = root / "versions" / Path(entry["file"]).with_suffix(".json")
    days = sessions(monday)
    end = (
        datetime.combine(datetime.fromisoformat(days[-1]).date() + timedelta(days=1), time.min, NY)
        .astimezone(UTC)
        .strftime("%Y%m%d-%H:%M:%S")
    )
    if not args.build_only:
        collect(
            parser().parse_args(
                [
                    "--universe",
                    args.universe,
                    "--output",
                    str(run),
                    "--end",
                    end,
                    *(["--retry"] if args.retry else []),
                    *(["--previous", str(prior_path)] if prior_path else []),
                ]
            )
        )
    previous = json.loads(prior_path.read_text()) if prior_path else None
    result = build(root, run, universe, monday, previous)
    publish(root, result)
    try:
        prune(root)
    except OSError as exc:
        print("NWD retention deferred: " + str(exc))
    try:
        from .liquidity_audit import audit

        audit(root, run, monday, sessions)
    except Exception as exc:
        print("NWD daily comparison deferred: " + str(exc))
    print(json.dumps(dict(version=result["version"], **result["summary"])))


if __name__ == "__main__":
    main()
