"""Revision-aware graph membership comes from actual attempts and persisted results."""

from __future__ import annotations

import json
from datetime import datetime

NODES = (
    "SOURCE",
    "W1",
    "W2",
    "W3",
    "W4",
    "ARCHIVE",
    "EVENT_DISCOVERY",
    "FIRST_ROUND_TRADE",
    "POLICY_RELATED_EVENT",
    "TRADE_INTENT",
    "FAILURE",
    "TRADE_EXECUTION",
    "TRADE_NOT_EXECUTED",
)
RESULTS = (
    "ARCHIVE",
    "EVENT_DISCOVERY",
    "BADCASE",
    "TRADE_INTENT",
    "FAILURE",
    "TRADE_EXECUTION",
    "TRADE_NOT_EXECUTED",
)


def project(
    store, ticker: str, summary: dict, incoming: list[dict]
) -> tuple[list[dict], list[dict]]:
    identity = summary["case_id"]
    with store.connect() as db:
        turns = {
            row[0]: json.loads(row[1])
            for row in db.execute(
                "SELECT id,payload FROM object_current WHERE kind='attempt' AND ticker=? "
                "AND parent=? AND valid_to IS NULL",
                (ticker, identity),
            )
        }
    for item in incoming:
        if item["kind"] == "attempt" and item.get("parent") == identity:
            turns[item["id"]] = item["data"]
    with store.connect() as db:
        executions = {
            row[0]: json.loads(row[1])
            for row in db.execute(
                "SELECT id,payload FROM object_current WHERE kind='execution' AND ticker=? "
                "AND parent=? AND valid_to IS NULL",
                (ticker, identity),
            )
        }
    for item in incoming:
        if (
            item["kind"] == "execution"
            and item["ticker"] == ticker
            and item.get("parent") == identity
        ):
            if item.get("data") is None:
                executions.pop(item["id"], None)
            else:
                executions[item["id"]] = item["data"]
    prior = store.get("graph_case", ticker, identity) or {"nodes": [], "edges": []}
    native = store.get("native:runtime_v2_cases", ticker, identity) or {}
    for item in incoming:
        if item["kind"] == "native:runtime_v2_cases" and item["id"] == identity:
            native = item["data"] or {}
    tag_nodes = set(summary.get("first_round_tags", [])) & {
        "FIRST_ROUND_TRADE",
        "POLICY_RELATED_EVENT",
    }
    nodes = {"SOURCE", *(r for r in summary["results"] if r in NODES), *tag_nodes}
    nodes.update(turn["node_id"] for turn in turns.values())
    execution = native.get("frozen_inputs", {}).get("w3_execution_state", {})
    if summary.get("initial_route") == "W3" and (execution.get("phase") == "trade_decision" or native.get("w3_trade_decision") or native.get("w3_result")):
        nodes.add("W3")
    if native.get("w4_status"):
        nodes.add("W4")
    edges = set()
    closed235 = native.get('frozen_inputs', {}).get('closed235', False)
    if "W4" in nodes:
        edges.add(("SOURCE", "W4"))
    if "W1" in nodes:
        edges.add(("W4" if closed235 and 'W4' in nodes else "SOURCE", "W1"))
    if "W2" in nodes:
        edges.add(
            (
                "W1"
                if summary["first_round_shape"] == "SEQUENTIAL" and "W1" in nodes
                else "SOURCE",
                "W2",
            )
        )
    for tag in tag_nodes:
        edges.update((node, tag) for node in ("W1", "W2") if node in nodes)
        if "W3" in nodes:
            edges.add((tag, "W3"))
    if "W3" in nodes and not tag_nodes:
        edges.update((node, "W3") for node in (("W1",) if closed235 else ("W1", "W2", "W4")) if node in nodes)
    for result in summary["results"]:
        if result not in NODES:
            continue
        if result in {"TRADE_EXECUTION", "TRADE_NOT_EXECUTED"}:
            # Execution is downstream of a durable formal intent, not W2/W3.
            if "TRADE_INTENT" in nodes:
                edges.add(("TRADE_INTENT", result))
            continue
        if summary["w3_status"] in {"RESOLVED", "FAILED", "FAILED_RETRYABLE"} and "W3" in nodes:
            origin = "W3"
        elif result == "ARCHIVE" and (native.get("w4_result") or {}).get("decision") == "DROP" and "W4" in nodes:
            origin = "W4"
        elif result == "EVENT_DISCOVERY" and "W1" in nodes:
            origin = "W1"
        else:
            origin = "W2" if "W2" in nodes else "W1" if "W1" in nodes else "SOURCE"
        if result != "TRADE_INTENT" or origin == "W3":
            edges.add((origin, result))
    records, counts = [], []
    for node in set(prior["nodes"]) | nodes:
        selected = [t for t in turns.values() if t["node_id"] == node]
        completed = [t["timing"]["completed_at"]["value"] for t in selected]
        started = [t["timing"]["first_started_at"]["value"] for t in selected]
        elapsed = None
        if selected and all(completed) and all(started):
            elapsed = str(
                (
                    max(map(datetime.fromisoformat, completed))
                    - min(map(datetime.fromisoformat, started))
                ).total_seconds()
            )
        final = native.get("w4_result" if node == "W4" else node.lower() + "_final") or {}
        if not final and not (node == "W3" and native.get("w3_result")):
            elapsed = None
        failed = (
            (node == "W4" and native.get("w4_status") == "FAILED")
            or (node == "W3" and summary["w3_status"] in {"FAILED", "FAILED_RETRYABLE"})
            or node == "FAILURE"
            and node in nodes
            or (
                summary["status"] in {"FAILED", "UNAVAILABLE"}
                and bool(selected)
                and not final
                and any(t["status"] == "FAILED" for t in selected)
            )
        )
        record = {
            "kind": "graph_member",
            "ticker": ticker,
            "id": identity + ":" + node,
            "parent": node,
            "day": summary["semantic_day"],
            "sort": summary["received_at"],
            "data": summary if node in nodes else None,
        }
        records.append(record)
        latest = max((value for value in completed if value), default=None)
        if node in {"TRADE_INTENT", "TRADE_EXECUTION"}:
            field = "first_fill_at" if node == "TRADE_EXECUTION" else "triggered_at"
            evidence = [
                item.get(field, {}).get("value")
                for item in executions.values()
                if node == "TRADE_INTENT"
                or item.get("execution_state")
                == ("EXECUTED" if node == "TRADE_EXECUTION" else "NOT_EXECUTED")
            ]
            # A terminal unsent intent may have no durable terminal timestamp.
            latest = max((value for value in evidence if value), default=None)
        elif node == "TRADE_NOT_EXECUTED":
            latest = None
        records.append(
            {
                "kind": "graph_observation",
                "ticker": ticker,
                "id": identity + ":" + node,
                "parent": node,
                "day": summary["semantic_day"],
                "sort": latest or summary["received_at"],
                "data": {"latest_at": latest} if latest else None,
            }
        )
        for metric, amount in {
            "graph_cases": int(node in nodes),
            "graph_failed": int(failed),
            "graph_low": int(final.get("confidence") == "low"),
            "graph_seconds": elapsed,
            "graph_samples": int(elapsed is not None),
        }.items():
            counts.append(
                {
                    "metric": metric,
                    "ticker": ticker,
                    "entity": identity + ":" + node,
                    "day": summary["semantic_day"],
                    "dimensions": {"node": node},
                    "value": amount,
                }
            )
        for result in RESULTS:
            counts.append(
                {
                    "metric": "graph_results",
                    "ticker": ticker,
                    "entity": identity + ":" + node + ":" + result,
                    "day": summary["semantic_day"],
                    "dimensions": {"node": node, "result": result},
                    "value": int(node in nodes and result in summary["results"]),
                }
            )
    for edge in set(tuple(e) for e in prior["edges"]) | edges:
        counts.append(
            {
                "metric": "graph_edges",
                "ticker": ticker,
                "entity": identity + ":" + ":".join(edge),
                "day": summary["semantic_day"],
                "dimensions": {"from": edge[0], "to": edge[1]},
                "value": int(edge in edges),
            }
        )
    records.append(
        {
            "kind": "graph_case",
            "ticker": ticker,
            "id": identity,
            "data": {"nodes": sorted(nodes), "edges": sorted(edges)},
        }
    )
    return records, counts
