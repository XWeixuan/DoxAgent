"""Owned execution summaries use highest-correction fills, never broker order status."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from doxagent.api_v2.dto import available, missing, validate
from doxagent.semantic_clock import semantic_day

from .projector import native
from .repository import ReadStore, encode, instant
from .trade_outcomes import with_execution_state


def allocation_detail(execution):
    """Small display summary; machine reason codes remain unchanged."""
    if execution.get("execution_version") == 2 and execution.get("plan"):
        plan = execution["plan"]
        parts = [
            f"主仓上限 ${Decimal(execution['main_limit_usd']):.2f}",
            f"首发 {plan['main_quantity']} 股",
        ]
        if plan.get("hedge_target"):
            coverage = execution.get("hedge_deviation") or {}
            target = coverage.get("target_usd", plan["hedge_target"])
            parts.append(f"对冲目标 ${Decimal(target):.2f}")
            if coverage.get("target") is not None:
                parts.append(f"目标 {coverage['target']} 股 / 成交 {coverage['actual']} 股 / 偏差 {coverage['delta']:+d} 股")
            if execution.get("main_finished_at"):
                parts.append(f"实际对冲 ${Decimal(execution.get('hedge_filled_notional', 0)):.2f}")
        return {"allocation_detail": " · ".join(parts)}
    if execution.get("allocation_policy_version") == 3 and execution.get("plan"):
        parts = [
            f"主仓上限 ${Decimal(execution['main_limit_usd']):.2f}",
            f"主仓授权 ${Decimal(execution['plan']['main_cap']):.2f}",
        ]
        if any(leg["role"] == "HEDGE" for leg in execution.get("legs", [])):
            parts += [
                f"对冲上限 ${Decimal(execution['hedge_hard_cap_usd']):.2f}",
                f"本组对冲授权 ${Decimal(execution['hedge_grant_usd']):.2f}",
                f"原目标倍率 {execution['trading_config']['hedge_ratio']}",
            ]
            diag = execution.get("allocation_diagnostics", {}).get("HEDGE", {})
            if diag.get("capped"):
                parts.append("按对冲额度封顶")
        if execution.get("actual_hedge_ratio") is not None:
            parts.append(f"实际倍率 {Decimal(execution['actual_hedge_ratio']):.4f}")
        return {"allocation_detail": " · ".join(parts)}
    diagnostics = execution.get("allocation_diagnostics", {})
    diagnostic = diagnostics.get("HEDGE") or diagnostics.get("MAIN")
    if not diagnostic:
        return {}
    plan = diagnostic.get("plan") or execution.get("plan") or {}
    ratio = diagnostic.get("target_ratio") or plan.get("target_ratio")
    lower = diagnostic.get("ratio_lower") or plan.get("ratio_lower")
    upper = diagnostic.get("ratio_upper") or plan.get("ratio_upper")

    def pct(value):
        return f"{Decimal(value) * 100:.2f}%"

    parts = []
    if diagnostic.get("reason") == "NO_VALID_INTEGER_COMBINATION":
        parts.append("预算与整数股约束下无合格组合")
    subreason = {
        "MAIN_BELOW_ONE_SHARE": "主仓理论额度不足一股",
        "TWO_LEGS_UNAFFORDABLE": "整组预算不足以购买两腿各一股",
        "INTEGER_RATIO_GAP": "允许比例内没有整数股组合",
        "NO_VALID_INCREMENT": "剩余预算与比例范围内无法补齐整数股对冲",
    }.get(diagnostic.get("subreason"))
    if subreason:
        parts.append(subreason)
    if ratio is not None:
        parts.append(f"目标 {pct(ratio)}")
    if lower is not None and upper is not None:
        parts.append(f"允许 {pct(lower)}–{pct(upper)}")
    actual = execution.get("actual_hedge_ratio")
    if actual is not None:
        parts.append(f"实际 {pct(actual)}")
    elif plan.get("actual_ratio") is not None:
        parts.append(f"预计 {pct(plan['actual_ratio'])}")
    budget = execution.get("nominal_budget_usd") or diagnostic.get("nominal_budget_usd")
    if budget is not None:
        parts.append(f"可用名义预算 ${Decimal(budget):.2f}")
    if diagnostic.get("reason") == "NO_VALID_INTEGER_COMBINATION":
        for key, label in [("main_price", "主仓规划价"), ("hedge_price", "对冲规划价")]:
            if diagnostic.get(key) is not None:
                parts.append(f"{label} ${Decimal(diagnostic[key]):.2f}")
    return {"allocation_detail": " · ".join(parts)} if parts else {}


def opaque(*parts: Any) -> str:
    return hashlib.sha256(encode(parts).encode()).hexdigest()


def pending_intent(store, ticker, intent):
    identity = intent["intent_id"]  # Native executor admission uses this same immutable identity.
    existing = store.get("execution", ticker, identity)
    if existing and existing["intake_status"] == "EXECUTION_ACCEPTED":
        return []
    pin = intent.get("execution_pin") or {}
    failure = intent.get("delivery_failure") or {}
    failure_detail = failure.get("detail")
    failure_reason = (
        f"{failure['code']}: {failure_detail}" if failure_detail else failure.get("code")
    )
    summary = {
        "execution_id": identity,
        "intent_id": identity,
        "case_id": intent["case_id"],
        "environment": available(pin["profile"]["environment"]) if pin else missing(),
        "profile_revision": available(pin["revision"]) if pin else missing(),
        "direction": intent["trade"]["decision"],
        "intent_status": intent["status"],
        "intake_status": (
            "REJECTED"
            if intent["status"] == "DELIVERY_FAILED"
            else "UNKNOWN"
            if intent["status"] == "UNKNOWN"
            else "NOT_RECEIVED"
        ),
        "entry_result": None,
        "entry_reason": failure_reason,
        "has_actual_fill": False,
        "triggered_at": available(instant(datetime.fromisoformat(intent["released_at"]))),
        "accepted_at": missing(),
        "first_fill_at": missing(),
        "filled_quantity": available("0"),
        "filled_notional_usd": available("0"),
    }
    summary = with_execution_state(summary)
    return [
        {
            "kind": "execution",
            "ticker": ticker,
            "id": identity,
            "parent": intent["case_id"],
            "sort": intent["released_at"],
            "data": validate("ExecutionSummary", summary),
        }
    ]


class ExecutionProjector:
    def __init__(self, store: ReadStore) -> None:
        self.store = store

    def find(self, table: str, identity: str) -> dict[str, Any]:
        with self.store.connect() as db:
            row = db.execute(
                "SELECT payload FROM object_current WHERE kind=? AND id=? AND valid_to IS NULL",
                ("native:" + table, identity),
            ).fetchone()
        if not row:
            raise ValueError("execution dependency not indexed")
        return json.loads(row[0])

    def rows(self, kind: str, ticker: str, parent: str) -> dict[str, dict]:
        with self.store.connect() as db:
            rows = db.execute(
                "SELECT id,payload FROM objects WHERE kind=? AND ticker=? AND parent=? "
                "AND valid_to IS NULL",
                (kind, ticker, parent),
            )
            return {r[0]: json.loads(r[1]) for r in rows}

    def project(self, event: dict, record: dict) -> tuple[list[dict], list[dict]]:
        table, value, row = event["table_name"], native(event), event["row"]
        if table not in {"te_executions", "te_jobs", "te_attempts", "te_fills", "te_events"}:
            return [], []
        fee = None
        job = None
        if table == "te_executions":
            execution = value
        elif table == "te_jobs":
            job = value
            execution = self.find("te_executions", job["execution_id"])
        elif table == "te_attempts":
            job = self.find("te_jobs", value["job_id"])
            execution = self.find("te_executions", job["execution_id"])
        else:
            if table == "te_events":
                if row["kind"] != "fees":
                    return [], []
                fee = value
                value = self.find("te_fills", opaque(row["account"], fee["exec_id"]))
            attempt = self.find("te_attempts", value["attempt_id"])
            job = self.find("te_jobs", attempt["job_id"])
            execution = self.find("te_executions", job["execution_id"])
        ticker, identity = execution["ticker"], execution["id"]
        intent = execution["intent"]
        case_id = intent.get("case_id") or intent.get("trade", {}).get("case_id")
        if not case_id:
            return [], []  # Historical test intake has no business Case provenance.
        if not self.store.get("business_provenance", ticker, case_id):
            raise ValueError("PROVENANCE_UNVERIFIED")
        record.update(ticker=ticker, parent=identity)
        record["id"] = (
            value["id"]
            if table in {"te_executions", "te_jobs", "te_attempts"}
            else (
                opaque(row["account"], row["exec_id"])
                if table == "te_fills"
                else event["entity_id"]
            )
        )
        records = []
        fills = self.rows("native:te_fills", ticker, identity)
        commissions = self.rows("commission", ticker, identity)
        if table == "te_fills":
            record["data"] = {
                **value,
                "family": row["family"],
                "correction": row["correction"],
                "leg": job["leg"],
                "role": job.get("role", "MAIN"),
                "traded_ticker": job.get("traded_ticker", job["ticker"]),
            }
            fills[record["id"]] = record["data"]
        if fee:
            key = opaque(row["account"], fee["exec_id"])
            commissions[key] = fee
            records.append(
                {"kind": "commission", "ticker": ticker, "id": key, "parent": identity, "data": fee}
            )
        if table == "te_attempts":
            order = validate(
                "OrderSummary",
                {
                    "order_attempt_id": value["id"],
                    "execution_id": identity,
                    "leg": job["leg"],
                    "role": job.get("role", "MAIN"),
                    "traded_ticker": job.get("traded_ticker", job["ticker"]),
                    "side": value["side"],
                    "order_type": value["order_type"],
                    "quantity": str(value["quantity"]),
                    "limit_price": str(value["limit_price"])
                    if value.get("limit_price") is not None
                    else None,
                    "state": value["state"],
                    "broker_status": value.get("broker_status"),
                    "sent_at": available(instant(datetime.fromisoformat(value["sent_at"])))
                    if value.get("sent_at")
                    else missing(),
                    "settled_at": available(instant(datetime.fromisoformat(value["settled_at"])))
                    if value.get("settled_at")
                    else missing(),
                },
            )
            records.append(
                {
                    "kind": "order",
                    "ticker": ticker,
                    "id": value["id"],
                    "parent": identity,
                    "sort": value["prepared_at"],
                    "data": order,
                }
            )
        effective: dict[str, dict] = {}
        for fill in fills.values():
            family = fill["family"]
            if family not in effective or fill["correction"] > effective[family]["correction"]:
                effective[family] = fill
        for family, fill in effective.items():
            commission = commissions.get(opaque(fill["account"], fill["exec_id"]))
            fee_value = missing("COMMISSION_PENDING")
            if commission and commission["currency"] == "USD":
                amount = Decimal(commission["commission"])
                if not amount.is_finite():
                    raise ValueError("invalid broker commission")
                fee_value = available(format(amount, "f"))
            elif commission:
                fee_value = missing("NOT_SUPPORTED", "UNAVAILABLE")
            public = validate(
                "Fill",
                {
                    "fill_id": opaque(fill["account"], fill["exec_id"]),
                    "execution_id": identity,
                    "order_attempt_id": fill["attempt_id"],
                    "correction_revision": fill["correction"],
                    "leg": fill["leg"],
                    "role": fill.get("role", "MAIN"),
                    "traded_ticker": fill.get("traded_ticker", ticker),
                    "side": fill["side"],
                    "executed_at": instant(datetime.fromisoformat(fill["time"])),
                    "quantity": str(fill["quantity"]),
                    "price": str(fill["price"]),
                    "commission_usd": fee_value,
                },
            )
            records.append(
                {
                    "kind": "fill",
                    "ticker": ticker,
                    "id": opaque(fill["account"], family),
                    "parent": identity,
                    "sort": public["executed_at"],
                    "data": public,
                }
            )
        positive = [f for f in effective.values() if Decimal(f["quantity"]) > 0]
        entry = [f for f in positive if f["leg"] == "ENTRY" and f.get("role", "MAIN") == "MAIN"]
        pin = intent.get("execution_pin") or {}
        environment = (pin.get("profile") or {}).get("environment")
        first_fill = min((f["time"] for f in entry), default=None)
        entry_jobs = self.rows("native:te_jobs", ticker, identity)
        if job and job["leg"] == "ENTRY":
            entry_jobs[job["id"]] = job
        waiting_reason = next(
            (item.get("error") for item in entry_jobs.values() if item["leg"] == "ENTRY"), None
        )
        summary = validate(
            "ExecutionSummary",
            with_execution_state(
                {
                    **(
                        {
                            "intent_action": {
                                **execution["intent_action"],
                                "locked_until": instant(
                                    datetime.fromisoformat(
                                        execution["intent_action"]["locked_until"]
                                    )
                                )
                                if execution["intent_action"].get("locked_until")
                                else None,
                            }
                        }
                        if execution.get("intent_action")
                        else {}
                    ),
                    "exit_strategy": execution.get("exit_strategy"),
                    "exit_summary": execution.get("exit_summary", []),
                    **(
                        {
                            "execution_group": dict(
                                **allocation_detail(execution),
                                state=execution.get("group_state", "OPENING"),
                                account_type=execution["account_type"],
                                budget_usd=execution.get("budget_usd"),
                                main_asset=execution["legs"][0]["traded_ticker"]
                                if execution.get("legs")
                                else ticker,
                                main_side=execution["legs"][0]["side"]
                                if execution.get("legs")
                                else ("BUY" if intent["trade"]["decision"] == "LONG" else "SELL"),
                                main_quantity=execution.get("leg_quantities", {}).get("MAIN", "0"),
                                hedge_asset=execution["legs"][1]["traded_ticker"]
                                if len(execution.get("legs", [])) > 1
                                else None,
                                hedge_quantity=execution.get("leg_quantities", {}).get(
                                    "HEDGE", "0"
                                ),
                                hedge_result=execution.get("hedge_status"),
                                hedge_reason=execution.get("hedge_entry_reason"),
                            )
                        }
                        if execution.get("ownership_version") == 2 and execution.get("legs")
                        else {}
                    ),
                    **(
                        dict(
                            execution_version=2,
                            finish_reason=execution.get("finish_reason"),
                            main_finished_at=instant(
                                datetime.fromisoformat(execution["main_finished_at"])
                            )
                            if execution.get("main_finished_at")
                            else None,
                        )
                        if execution.get("execution_version") == 2
                        else {}
                    ),
                    "execution_id": identity,
                    "intent_id": intent["intent_id"],
                    "case_id": case_id,
                    "environment": available(environment) if environment else missing(),
                    "profile_revision": available(execution["profile_revision"]),
                    "direction": intent["trade"]["decision"],
                    "intent_status": "EXECUTION_ACCEPTED",
                    "intake_status": "EXECUTION_ACCEPTED",
                    "entry_result": execution.get("entry_result"),
                    "entry_reason": execution.get("entry_reason") or waiting_reason,
                    "has_actual_fill": bool(positive),
                    "triggered_at": available(
                        instant(datetime.fromisoformat(intent["released_at"]))
                    )
                    if intent.get("released_at")
                    else missing(),
                    "accepted_at": available(
                        instant(datetime.fromisoformat(execution["created_at"]))
                    ),
                    "first_fill_at": available(instant(datetime.fromisoformat(first_fill)))
                    if first_fill
                    else missing(),
                    "filled_quantity": available(
                        format(sum((Decimal(f["quantity"]) for f in entry), Decimal(0)), "f")
                    ),
                    "filled_notional_usd": available(
                        format(
                            sum(
                                (Decimal(f["quantity"]) * Decimal(f["price"]) for f in entry),
                                Decimal(0),
                            ),
                            "f",
                        )
                    ),
                }
            ),
        )
        records.append(
            {
                "kind": "execution",
                "ticker": ticker,
                "id": identity,
                "parent": case_id,
                "sort": summary["accepted_at"]["value"],
                "data": summary,
            }
        )
        contributions = [
            {
                "metric": "trade_executed",
                "ticker": ticker,
                "entity": identity,
                "day": str(
                    semantic_day(datetime.fromisoformat(first_fill or execution["created_at"]))
                ),
                "dimensions": {"environment": environment},
                "value": "1" if entry else "0",
            }
        ]
        policy_id = intent["trade"].get("executed_policy_id")
        ar = intent["trade"].get("activation_revision")
        if policy_id and not ar and intent["trade"].get("executed_condition_id"):
            case = self.store.get("native:runtime_v2_cases", ticker, case_id) or {}
            active = (
                self.store.get(
                    "activation_revision",
                    ticker,
                    case.get("version_pin", {}).get("activation_revision_id") or "",
                )
                or {}
            )
            artifact = active.get("policy_set", {}).get("artifact_id")
            if artifact:
                from .lifecycle import rows

                detail = next(
                    (
                        d
                        for d in rows(self.store, "policy_detail", ticker, artifact).values()
                        if d["summary"]["policy_id"] == policy_id
                    ),
                    None,
                )
                ar = detail["summary"]["policy_revision_id"] if detail else None
        if policy_id and ar:
            contributions.append(
                {
                    **contributions[0],
                    "metric": "policy_executed",
                    "dimensions": {
                        "business_key": policy_id + ":" + ar,
                        "policy_id": policy_id,
                        "ar": ar,
                    },
                }
            )
        return records, contributions
