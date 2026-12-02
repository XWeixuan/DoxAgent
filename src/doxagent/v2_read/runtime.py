"""Turn-level timing and invocation contributions from immutable Runtime receipts."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from doxagent.api_v2.dto import available, missing, validate
from doxagent.api_v2.errors import ApiFailure
from doxagent.semantic_clock import semantic_day

from .repository import instant
from .usage import accounting, observations


def hot_path_contributions(store: Any, case: dict[str, Any]) -> list[dict]:
    """R1/R2 plus W2 R3 determine wall time; W1 extraction runs outside this interval."""
    ticker, identity = case["source"]["snapshot"]["ticker"], case["case_id"]
    value = None
    light = case.get("version_pin", {}).get("running_mode", "FULL") == "LIGHTWEIGHT"
    if case["runtime_mode"] == "REALTIME" and case.get("w1_final") and (light or case.get("w2_final")):
        with store.connect() as db:
            turns = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM object_current WHERE kind='attempt' AND ticker=? "
                    "AND parent=? AND valid_to IS NULL AND route IN ('W1','W2','W4')",
                    (ticker, identity),
                )
            ]
        turns = [
            turn
            for turn in turns
            if turn["round"] in {"R1", "R2"} or (turn["node_id"] == "W2" and turn["round"] == "R3")
        ]
        if (
            turns
            and {turn["node_id"] for turn in turns} == (
                {"W1", "W4"} if light and any(t["node_id"] == "W4" for t in turns)
                else {"W1"} if light else {"W1", "W2"}
            )
            and all(
                turn["timing"]["first_started_at"]["value"]
                and turn["timing"]["completed_at"]["value"]
                for turn in turns
            )
        ):
            starts = [
                datetime.fromisoformat(t["timing"]["first_started_at"]["value"]) for t in turns
            ]
            ends = [datetime.fromisoformat(t["timing"]["completed_at"]["value"]) for t in turns]
            value = str((max(ends) - min(starts)).total_seconds())
    return [
        {
            "metric": metric,
            "ticker": ticker,
            "entity": identity,
            "day": case["trading_date"],
            "value": amount,
        }
        for metric, amount in (
            ("hot_path_le600_seconds", value if value is not None and float(value)<=600 else None),
            ("hot_path_le600_samples", "1" if value is not None and float(value)<=600 else "0"),
        )
    ]


def timing(start: str | None, end: str | None) -> dict[str, Any]:
    begin = datetime.fromisoformat(start) if start else None
    finish = datetime.fromisoformat(end) if end else None
    if begin and finish and finish < begin:
        raise ValueError("invalid recorded interval")
    return {
        "first_started_at": available(instant(begin)) if begin else missing(),
        "completed_at": available(instant(finish)) if finish else missing(),
        "wall_seconds": available((finish - begin).total_seconds())
        if begin and finish
        else missing(),
        "basis": "RECORDED" if begin and finish else "UNAVAILABLE",
    }


def turn_records(turn: dict[str, Any], case: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    ticker = case["source"]["snapshot"]["ticker"]
    attempt = {
        "attempt_id": turn["turn_id"],
        "turn_id": turn["turn_id"],
        "node_id": turn["lane"],
        "round": turn["round_name"],
        "ordinal": turn["attempt_number"],
        "attempt_number": turn["attempt_number"],
        "context_mode": turn.get("context_mode", "EXPLICIT"),
        "status": "SUCCEEDED" if turn["status"] == "OK" else "FAILED",
        "timing": timing(turn.get("started_at"), turn.get("finished_at")),
        "model_interval": turn.get("model_interval"),
        "error": ApiFailure(turn["error_code"]).payload(turn["turn_id"])["error"]
        if turn.get("error_code")
        else None,
    }
    records = [
        {
            "kind": "attempt",
            "ticker": ticker,
            "id": turn["turn_id"],
            "parent": turn["case_id"],
            "route": turn["lane"],
            "sort": turn["created_at"],
            "data": validate("ModelAttempt", attempt),
        }
    ]
    day = semantic_day(datetime.fromisoformat(turn.get("started_at") or turn["created_at"]))
    usage = {
        key: turn.get(key)
        for key in (
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "cache_write_input_tokens",
            "cache_write_5m_input_tokens",
            "cache_write_1h_input_tokens",
            "provider_usage",
            "reasoning_tokens",
            "cache_ttl",
            "provider_endpoint",
            "region",
            "normalization_version",
        )
    }
    normalized, money = accounting(
        turn["model"], turn["provider"], "API", turn.get("started_at"), usage
    )
    price = (
        available(format(money["total_cost_usd"], "f"))
        if money["total_cost_usd"] is not None
        else missing(money["reason"] or "NOT_RECORDED")
    )
    dimensions = {
        "scope": "API",
        "node": turn["lane"],
        "round": turn["round_name"],
        "model": turn["model"],
        "provider": turn["provider"],
    }
    records.append(
        {
            "kind": "usage",
            "ticker": ticker,
            "id": turn["turn_id"],
            "day": str(day),
            "parent": turn["case_id"],
            "data": {
                "invocation_id": turn["turn_id"],
                "scope": "API",
                "node": turn["lane"],
                "model": turn["model"],
                "provider": turn["provider"],
                "round": turn["round_name"],
                "normalization_version": normalized["normalization_version"],
                "usage": normalized,
                "accounting": {
                    key: format(value, "f") if isinstance(value, Decimal) else value
                    for key, value in money.items()
                },
                "upstream_provider": (turn.get("provider_usage") or {}).get("response_provider"),
                "attribution_basis": "STARTED_AT" if turn.get("started_at") else "CREATED_AT",
                "cost_usd": price,
                "timing": attempt["timing"],
                "coverage": "COMPLETE" if normalized["total_tokens"] is not None else "PARTIAL",
            },
        }
    )
    contributions = []
    values = observations(turn["model"], turn["provider"], "API", turn.get("started_at"), usage)
    for metric, value in values.items():
        contributions.append(
            {
                "metric": metric,
                "ticker": ticker,
                "entity": turn["turn_id"],
                "day": str(day),
                "dimensions": dimensions,
                "value": value,
            }
        )
    return records, contributions


def worker_records(value: dict) -> tuple[list[dict], list[dict]]:
    job, ticker = value["job"], value["ticker"]
    case_id = value.get("case_id")
    if value["node"] != "persistent_runtime_w3" or not case_id:
        return worker_usage(value)
    interval = timing(job.get("started_at"), job.get("finished_at"))
    attempt = validate(
        "ModelAttempt",
        {
            "attempt_id": job["job_id"],
            "turn_id": job.get("turn_id"),
            "node_id": "W3",
            "round": "AGENT",
            "phase": value.get("task_phase"),
            "model_interval": {"start": (job.get("resource_receipt",{}).get("execution_timing") or {}).get("sdk_dispatched_at"), "end": (job.get("resource_receipt",{}).get("execution_timing") or {}).get("sdk_completed_at")},
            "model_completed_at": (job.get("resource_receipt",{}).get("execution_timing") or {}).get("model_completed_at"),
            "ordinal": value["ordinal"],
            "attempt_number": value["ordinal"],
            "status": {
                "queued": "PENDING",
                "running": "RUNNING",
                "succeeded": "SUCCEEDED",
                "failed": "FAILED",
                "cancelled": "CANCELLED",
            }[job["status"]],
            "timing": interval,
            "sdk_seconds": available(job["telemetry"]["sdk_duration_ms"] / 1000)
            if (job.get("telemetry") or {}).get("sdk_duration_ms") is not None
            else missing(),
            "error": ApiFailure(job["error_code"]).payload(job["job_id"])["error"]
            if job.get("error_code")
            else None,
        },
    )
    usage = (job.get("telemetry") or {}).get("observed_usage") or {}
    day = str(semantic_day(datetime.fromisoformat(job.get("started_at") or job["created_at"])))
    records = [
        {
            "kind": "attempt",
            "ticker": ticker,
            "id": job["job_id"],
            "parent": case_id,
            "route": "W3",
            "sort": job.get("started_at") or job["created_at"],
            "data": attempt,
        },
        {
            "kind": "usage",
            "ticker": ticker,
            "id": "codex:" + job["job_id"],
            "parent": case_id,
            "day": day,
            "data": {
                "invocation_id": job["job_id"],
                "scope": "CODEX",
                "node": "W3",
                "round": "AGENT",
                "model": value["model"],
                "provider": value.get("provider") or "unknown",
                "timing": interval,
                "usage": usage,
                "cost_usd": missing("CODEX_SUBSCRIPTION_NOT_PRICED", "NOT_APPLICABLE"),
                "coverage": "COMPLETE"
                if (job.get("telemetry") or {}).get("usage_complete", False)
                and usage
                and all(v is not None for v in usage.values())
                else "PARTIAL",
            },
        },
    ]
    contributions = [
        {
            "metric": metric,
            "ticker": ticker,
            "entity": "codex:" + job["job_id"],
            "day": day,
            "dimensions": {
                "scope": "CODEX",
                "node": "W3",
                "round": "AGENT",
                "model": value["model"],
                "provider": value.get("provider") or "unknown",
            },
            "value": amount,
        }
        for metric, amount in observations(
            value["model"],
            value.get("provider") or "unknown",
            "CODEX",
            job.get("started_at"),
            usage,
        ).items()
    ]
    return records, contributions


def worker_usage(value):
    job, ticker = value["job"], value["ticker"]
    if not job.get("started_at"):
        return [], []  # Queued work is not an observed invocation.
    identity = "codex:" + job["job_id"]
    day = str(semantic_day(datetime.fromisoformat(job["started_at"])))
    usage = (job.get("telemetry") or {}).get("observed_usage") or {}
    dimensions = {
        "scope": "CODEX",
        "node": value["node"],
        "round": value.get("round") or "AGENT",
        "model": value.get("model") or "unknown",
        "provider": value.get("provider") or "unknown",
    }
    record = {
        "kind": "usage",
        "ticker": ticker,
        "id": identity,
        "day": day,
        "parent": value.get("initialization_id") or value.get("run_id"),
        "data": {
            "invocation_id": identity,
            **dimensions,
            "usage": usage,
            "timing": timing(job["started_at"], job.get("finished_at")),
            "cost_usd": missing("CODEX_SUBSCRIPTION_NOT_PRICED", "NOT_APPLICABLE"),
            "coverage": "COMPLETE"
            if (job.get("telemetry") or {}).get("usage_complete", False)
            and usage
            and all(v is not None for v in usage.values())
            else "PARTIAL",
        },
    }
    counts = [
        {
            "metric": name,
            "ticker": ticker,
            "entity": identity,
            "day": day,
            "dimensions": dimensions,
            "value": amount,
        }
        for name, amount in observations(
            dimensions["model"], dimensions["provider"], "CODEX", job["started_at"], usage
        ).items()
    ]
    return [record], counts


def w3_contributions(store: Any, case: dict) -> list[dict]:
    ticker, identity = case["source"]["snapshot"]["ticker"], case["case_id"]
    duration = None
    with store.connect() as db:
        turns = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM object_current WHERE kind='attempt' AND ticker=? "
                "AND parent=? AND route='W3' AND valid_to IS NULL",
                (ticker, identity),
            )
        ]
    if (
        turns
        and case["status"] in {"COMPLETED", "FAILED", "UNAVAILABLE"}
        and all(
            t["timing"]["first_started_at"]["value"] and t["timing"]["completed_at"]["value"]
            for t in turns
        )
    ):
        starts = [datetime.fromisoformat(t["timing"]["first_started_at"]["value"]) for t in turns]
        ends = [datetime.fromisoformat(t["timing"]["completed_at"]["value"]) for t in turns]
        duration = str((max(ends) - min(starts)).total_seconds())
    return [
        {
            "metric": metric,
            "ticker": ticker,
            "entity": identity,
            "day": case["trading_date"],
            "value": amount,
        }
        for metric, amount in (
            ("w3_seconds", duration),
            ("w3_samples", "1" if duration is not None else "0"),
        )
    ]
