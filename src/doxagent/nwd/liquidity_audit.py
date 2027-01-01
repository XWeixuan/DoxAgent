"""Weekly retrospective daily comparison using receipts already collected."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from .liquidity import NY, features
from .liquidity_collect import atomic


def audit(root, run, monday, sessions, db_path="/data/runtime/runtime.sqlite3"):
    root, run = Path(root), Path(run)
    if not Path(db_path).exists():
        return
    lower = datetime.combine(monday - timedelta(days=7), time.min, NY).astimezone(UTC)
    upper = datetime.combine(monday, time.min, NY).astimezone(UTC)
    with sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2) as db:
        db.execute("pragma query_only=on")
        rows = db.execute(
            "SELECT key,json_extract(payload,'$.target_ticker'),"
            "json_extract(payload,'$.publication.lower'),json_extract(payload,'$.status'),"
            "json_extract(payload,'$.liquidity') FROM runtime_values "
            "WHERE namespace='nwd_cases' AND json_extract(payload,'$.status') "
            "IN ('NO_TRADE','INTENT_RECORDED') "
            "AND julianday(json_extract(payload,'$.publication.lower'))>=julianday(?) "
            "AND julianday(json_extract(payload,'$.publication.lower'))<julianday(?)",
            (lower.isoformat(), upper.isoformat()),
        ).fetchall()
    output, cache = [], {}
    for key, symbol, publication, status, evidence in rows:
        saved = json.loads(evidence) if evidence else {}
        path = run / "receipts" / (hashlib.sha256(symbol.encode()).hexdigest()[:24] + ".json")
        receipt = json.loads(path.read_text()) if path.exists() else {}
        day = datetime.fromisoformat(publication).astimezone(NY).date()
        daily = features(receipt.get("response", {}).get("bars", []), sessions(day))
        if saved.get("version"):
            if saved["version"] not in cache:
                p = root / "versions" / (saved["version"] + ".json")
                cache[saved["version"]] = json.loads(p.read_text())["rows"] if p.exists() else {}
            old = cache[saved["version"]].get(symbol, {})
            if old.get("con_id") != receipt.get("contract", {}).get("con_id"):
                daily = dict(status="UNKNOWN", reasons=["IDENTITY_CHANGED"])
        output.append(
            dict(
                case_id=key,
                ticker=symbol,
                publication=publication,
                actual_w3_status=status,
                weekly=saved or {"status": "NOT_EVALUATED"},
                retrospective_daily=daily,
            )
        )
    atomic(
        root / "audit" / (str(monday) + "-daily-comparison.json"),
        dict(
            completed_w3=len(rows),
            rows=output,
            generated_at=datetime.now(UTC).isoformat(),
            window_start=lower.isoformat(),
            window_end=upper.isoformat(),
            calendar_week_complete=datetime.now(UTC) >= upper,
            basis="Retrospective daily benchmark; original weekly evidence is immutable",
        ),
    )
