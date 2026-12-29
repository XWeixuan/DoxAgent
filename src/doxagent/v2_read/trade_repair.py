"""Exclusive read-model repair. No runtime mutations, business delivery or broker imports."""

from __future__ import annotations

import hashlib

from .executions import ExecutionProjector
from .pnl import project
from .repository import encode
from .trade_outcomes import project_case_trade

KINDS = {"execution", "case", "fill", "realized_pnl"}
METRICS = {"trade_executed", "executed_cases", "policy_executed"} | {
    env + "_realized_net_pnl" + suffix
    for env in ("live", "paper")
    for suffix in ("", "_samples", "_provisional")
}


def witnesses(db, records, metrics):
    result = {}
    for item in records:
        key = (item["kind"], item["ticker"], item["id"])
        if key[0] not in KINDS:
            raise ValueError("TRADE_REBUILD_NOT_DERIVED")
        row = db.execute(
            "SELECT position FROM entity_watermarks WHERE source='runtime' "
            "AND kind=? AND ticker=? AND id=?",
            key,
        ).fetchone()
        if not row:
            raise ValueError("TRADE_OBJECT_POSITION_MISSING")
        result[("object", *key)] = row[0]
    for item in metrics:
        key = (item["metric"], item["ticker"], item["entity"])
        if key[0] not in METRICS:
            raise ValueError("TRADE_REBUILD_NOT_DERIVED")
        row = db.execute(
            "SELECT position FROM contribution_watermarks WHERE source='runtime' "
            "AND metric=? AND ticker=? AND entity=?",
            key,
        ).fetchone()
        if not row:
            raise ValueError("TRADE_METRIC_POSITION_MISSING")
        result[("metric", *key)] = row[0]
    return result


def check_witnesses(db, records, metrics, expected):
    if not expected or witnesses(db, records, metrics) != expected:
        raise ValueError("TRADE_REBUILD_POSITION_CHANGED")


def rebuild(store, ticker, identity):
    """Re-read the latest indexed facts. Never overlay the historical repair payload.

    No new source position is issued. Same-coordinate updates are limited to
    witnessed derived keys and use the ordinary history and metric delta writer.
    """
    with store.connect() as db:
        revision = store.highwater(db)
    mapper = ExecutionProjector(store)
    group = store.get("native:te_executions", ticker, identity)
    if not group or group["ticker"] != ticker or group["id"] != identity:
        raise ValueError("TRADE_NATIVE_MISSING")
    records, metrics = mapper.project(
        dict(table_name="te_executions", native_value=group, row={}), {}
    )
    summary = next(r for r in records if r["kind"] == "execution")
    case = store.get("case", ticker, summary["parent"])
    if case:
        record, count = project_case_trade(store, ticker, case, records)
        records.append(record)
        metrics.append(count)
    for leg in group.get("legs") or [{"id": identity}]:
        lot = store.get("native:te_lots", ticker, leg["id"])
        if lot:
            if lot.get("group_id", lot["id"]) != identity:
                raise ValueError("TRADE_LOT_SCOPE")
            income, counts = project(
                store,
                dict(table_name="te_lots", native_value=lot),
                [{"kind": "native:te_lots", "data": lot}],
            )
            records.extend(income)
            metrics.extend(counts)
    with store.connect() as db:
        observed = witnesses(db, records, metrics)
    digest = hashlib.sha256(
        encode([revision, sorted(observed.items()), records, metrics]).encode()
    ).hexdigest()
    return store.ingest(
        "runtime",
        "trade-rebuild:" + digest,
        records,
        contributions=metrics,
        trade_rebuild=(revision, observed),
    )
