"""Generate forward and reverse CLI payloads from a read-only Bus snapshot.

No database changes. The existing terms apply command owns CAS and validation.
Store output outside the source tree. Regenerate and review on baseline drift.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from doxagent.fast_sources import FAST_MATCH_REQUIRED
from doxagent.message_bus_v2.monitoring_terms import TickerMonitoringTerms, prepare_terms

PACKAGE = Path(__file__).resolve().parents[2] / "deploy" / "fast-lane-expansion-20261228"


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError("duplicate key in migration package")
    return obj


def package():
    policy = json.loads((PACKAGE / "terms.json").read_text("utf8"), object_pairs_hook=_unique)
    env = dict(
        line.split("=", 1)
        for line in (PACKAGE / "scheduler.env.example").read_text().splitlines()
        if line and not line.startswith("#")
    )
    tickers = env["DOXAGENT_FAST_LANE_TICKERS"].split(",")
    sources = env["DOXAGENT_FAST_LANE_SOURCE_IDS"].split(",")
    if (
        len(tickers) != 44
        or set(tickers) != policy.keys()
        or len(policy) != 44
        or len(sources) != 10
        or set(sources) != FAST_MATCH_REQUIRED | {"sec_edgar", "corporate_ir_press_releases"}
    ):
        raise ValueError("unexpected Fast Lane scope")
    return policy


def build(ticker, revision, raw, rule):
    if revision != rule["revision"] or hashlib.sha256(raw.encode()).hexdigest() != rule["sha256"]:
        raise ValueError(f"{ticker}: baseline changed, review before migration")
    saved = json.loads(raw)
    if saved["ticker"] != ticker or saved.get("massive_fastlane"):
        raise ValueError(f"{ticker}: unexpected head")
    fast = saved["massive_l2"] if rule.get("copy_massive_l2") else rule["rules"]
    if not fast.get("en", {}).get("groups"):
        raise ValueError(f"{ticker}: empty issuer terms")
    result = {}
    base = saved
    for index, (name, rules) in enumerate((("forward", fast), ("rollback", {}))):
        data = dict(saved, expected_revision=revision + index, massive_fastlane=rules)
        terms, encoded = prepare_terms(
            TickerMonitoringTerms.model_validate(data), base, set(), {"en"}
        )
        base = json.loads(encoded)
        if {k: v for k, v in base.items() if k != "massive_fastlane"} != dict(
            saved, expected_revision=revision + index
        ):
            raise ValueError(f"{ticker}: unrelated configuration would change")
        result[name] = (terms.model_dump(mode="json"), encoded)
    return result


def generate(database, output):
    rows = {}
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        for ticker, rule in package().items():
            head = db.execute(
                "SELECT current_revision,config_json FROM ticker_monitoring_terms h "
                "JOIN ticker_monitoring_term_revisions r ON r.ticker=h.ticker "
                "AND r.revision=h.current_revision "
                "WHERE h.ticker=?",
                (ticker,),
            ).fetchone()
            if not head:
                raise ValueError(f"{ticker}: missing head")
            rows[ticker] = build(ticker, *head, rule)
    output.mkdir(parents=True, exist_ok=False)
    manifest = {}
    for t, changes in rows.items():
        for name, (data, encoded) in changes.items():
            key = f"{t}-{name}.json"
            (output / key).write_bytes(json.dumps(data, ensure_ascii=False, indent=2).encode())
            manifest[key] = dict(
                expected_revision=data["expected_revision"],
                bytes=len(encoded.encode()),
                stored_sha256=hashlib.sha256(encoded.encode()).hexdigest(),
            )
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    generate(args.database, args.output)
