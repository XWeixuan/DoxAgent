"""Bounded read-only production portfolio and acquisition receipt."""

import argparse, json, sqlite3
from datetime import datetime, UTC
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.materials_sources import SOURCES, subscription_ids
from doxagent.message_bus_v2.collection_plane.store import path_for

p = argparse.ArgumentParser()
p.add_argument("--since", required=True)
a = p.parse_args()
s = DoxAgentSettings()
r = MessageBusV2Repository(s.message_bus_v2_sqlite_path, initialize=False)
out = {
    "at": datetime.now(UTC).isoformat(),
    "since": a.since,
    "tickers": {},
    "acquisition": [],
    "ir": [],
}
for t in ["USAR", "UAMY", "ALM", "SECZ"]:
    b = r.list_bindings(ticker=t)
    terms = MonitoringTermsService(r).get(t)
    out["tickers"][t] = {
        "state": r.get_ticker_state(t).status.value,
        "terms_revision": terms[0] if terms else 0,
        "languages": sorted(terms[1].l2) if terms else [],
        "bindings": len(b),
        "disabled": [x.source_id for x in b if not x.enabled or not x.polling.enabled],
        "missing": sorted(
            (subscription_ids(r.list_sources(), t) or set()) - {x.source_id for x in b}
        ),
        "ir_parameters": next(
            (x.source_parameters for x in b if x.source_id == "corporate_ir_press_releases"), None
        ),
        "reuters": any(x.source_id == "reuters_site_search" for x in b),
    }
for sid, expected in [("nist_news", {"IONQ", "USAR"}), ("dla_strategic_materials", {"UAMY"})]:
    actual = {b.ticker for b in r.list_bindings(source_id=sid)}
    assert actual == expected, (sid, actual)
assert not out["tickers"]["UAMY"]["reuters"]
for e in r.get_source("corporate_ir_press_releases").default_parameters["endpoints"]:
    if e["owner_ticker"] in {"USAR", "UAMY", "ALM"}:
        out["ir"].append(e)
sids = [*SOURCES, "nist_news", "corporate_ir_press_releases"]
with sqlite3.connect(path_for(r.path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5) as d:
    d.execute("PRAGMA query_only=ON")
    d.row_factory = sqlite3.Row
    q = (
        "SELECT source_id,ticker,unit,status,count(*) n,min(dispatch_at) first,max(dispatch_at) last FROM cycles INDEXED BY cycles_time WHERE dispatch_at>=? AND source_id IN ("
        + ",".join("?" for _ in sids)
        + ") AND ticker IN ('USAR','UAMY','ALM','IONQ') GROUP BY source_id,ticker,unit,status"
    )
    out["acquisition"] = [dict(x) for x in d.execute(q, [a.since, *sids])]
    out["terminal_non_capture"] = [
        dict(x)
        for x in d.execute(
            "SELECT source_id,ticker,unit,status,reason,finished_at FROM cycles INDEXED BY cycles_time WHERE dispatch_at>=? AND finished_at IS NOT NULL AND status != 'CAPTURED' AND ticker IN ('USAR','UAMY','ALM','IONQ') AND source_id IN ("
            + ",".join("?" for _ in sids)
            + ") ORDER BY dispatch_at DESC LIMIT 40",
            [a.since, *sids],
        )
    ]
    from collections import defaultdict
    from statistics import median
    from math import ceil

    import time

    deadline = time.monotonic() + 5
    d.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
    rows = d.execute(
        "SELECT source_id,ticker,unit,dispatch_at,data_json FROM cycles INDEXED BY cycles_time WHERE dispatch_at>=? AND status='CAPTURED' AND ticker IN ('USAR','UAMY','ALM','IONQ') AND source_id IN ("
        + ",".join("?" for _ in sids)
        + ") ORDER BY dispatch_at",
        [a.since, *sids],
    ).fetchall()
    stats = defaultdict(
        lambda: {
            "logical_captures": 0,
            "physical_ids": set(),
            "intervals": [],
            "dispatch_to_received": [],
        }
    )
    previous = {}
    for row in rows:
        proof = json.loads(row["data_json"])
        received = proof.get("listing_received_at")
        v = stats[row["source_id"]]
        v["logical_captures"] += 1
        if proof.get("winning_request_id"):
            v["physical_ids"].add(proof["winning_request_id"])
        if received:
            at = datetime.fromisoformat(received)
            key = (row["source_id"], row["ticker"], row["unit"])
            if key in previous:
                v["intervals"].append((at - previous[key]).total_seconds())
            previous[key] = at
            v["dispatch_to_received"].append(
                (at - datetime.fromisoformat(row["dispatch_at"])).total_seconds()
            )

    def quantiles(values):
        values = sorted(values)
        return (
            {
                "n": len(values),
                "median": round(median(values), 3),
                "p95": round(values[ceil(len(values) * 0.95) - 1], 3),
                "max": round(values[-1], 3),
            }
            if values
            else None
        )

    out["cadence"] = {
        sid: {
            "logical_captures": v["logical_captures"],
            "unique_validated_physical_lists": len(v["physical_ids"]),
            "list_receive_interval_seconds": quantiles(v["intervals"]),
            "dispatch_to_list_seconds": quantiles(v["dispatch_to_received"]),
        }
        for sid, v in stats.items()
    }
# Only indexed intake rows from this observation window; no full archive scan.
with r._connect() as d:
    records = d.execute(
        "SELECT data_json FROM raw_messages INDEXED BY idx_mbv2_raw_processing WHERE processing_status IN ('pending','processing','completed','failed') AND collected_at>=? AND ticker IN ('USAR','UAMY','ALM','IONQ') AND source_id IN ("
        + ",".join("?" for _ in sids)
        + ") ORDER BY collected_at LIMIT 100",
        [a.since, *sids],
    ).fetchall()
    out["new_intake"] = [
        {
            k: m.get(k)
            for k in [
                "ticker",
                "source_id",
                "title",
                "url",
                "published_at",
                "collected_at",
                "first_seen_at",
                "publication_time_basis",
                "bootstrap_suppressed",
                "processing_status",
            ]
        }
        for row in records
        if (m := json.loads(row[0]))
    ]
print(json.dumps(out))
