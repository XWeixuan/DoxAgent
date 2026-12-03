"""Case and invocation history stay tied to their ticker and frozen read watermark."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request

from doxagent.v2_read.metrics import Metrics

from .errors import ApiFailure


RUNTIME_METRICS = (
            "w4_pass_cases", "w4_drop_cases",
            "processed_cases",
            "new_cases",
            "old_cases",
            "hit_cases",
            "w3_cases",
            "new_fact_candidates",
            "executed_cases",
            "policy_decided_cases",
            "hot_path_le600_seconds",
            "related_cases", "long_w3_cases", "non_model_seconds", "non_model_samples",
            "w3_model_le600_seconds", "w3_model_le600_samples",
            "hot_path_le600_samples",
            "w3_seconds",
            "w3_samples",
        )


def prime_runtime_metrics(store, view, tickers):
    period = view["wire"]["period"]
    days = None if period["selected"] == "ALL" else period["current"]["trading_days"]
    previous = period["previous"]["trading_days"] if period["previous"] else []
    service = Metrics(store)
    service.prime(RUNTIME_METRICS, tickers, view["seq"], [days, previous])
    return service


def runtime_metrics_data(store, ticker, view, service=None):
    period = view["wire"]["period"]
    days = None if period["selected"] == "ALL" else period["current"]["trading_days"]
    previous = period["previous"]["trading_days"] if period["previous"] else None
    service = service or prime_runtime_metrics(store, view, [ticker])
    values = {
        name: service.metric(name, [ticker], view["seq"], days=days, previous_days=previous)
        for name in (
            "w4_pass_cases", "w4_drop_cases",
            "processed_cases",
            "new_cases",
            "old_cases",
            "hit_cases",
            "w3_cases",
            "new_fact_candidates",
            "executed_cases", "related_cases", "long_w3_cases",
        )
    }
    for name, numerator, denominator, unit in (
        ("hit_case_ratio", "hit_cases", "policy_decided_cases", "RATIO"),
        ("hot_path_mean_seconds", "hot_path_le600_seconds", "hot_path_le600_samples", "SECONDS"),
        ("w3_mean_seconds", "w3_model_le600_seconds", "w3_model_le600_samples", "SECONDS"),
        ("non_model_mean_seconds", "non_model_seconds", "non_model_samples", "SECONDS"),
    ):
        values[name] = service.quotient(
            name,
            numerator,
            denominator,
            [ticker],
            view["seq"],
            days=days,
            previous_days=previous,
            unit=unit,
            comparison_applicable=period["comparison_applicable"],
        )
    # Count zeros are meaningful once either successful verdict is present.
    from decimal import Decimal
    from .dto import available, coverage, missing
    from doxagent.v2_read.metrics import compare, decimal_text
    ratios = []
    for window, field in ((days, "current"), (previous, "previous")):
        counts = [service.value("w4_" + name + "_cases", [ticker], view["seq"], days=window)
                  for name in ("pass", "drop")] if field == "current" or window else [Decimal(0), Decimal(0)]
        total = sum(counts)
        for name, count in zip(("pass", "drop"), counts):
            values["w4_" + name + "_cases"][field] = available(decimal_text(count)) if total else missing()
        ratios.append(counts[0] / total if total else None)
    values["w4_pass_ratio"] = dict(
        metric_id="w4_pass_ratio", unit="RATIO",
        current=available(decimal_text(ratios[0])) if ratios[0] is not None else missing(),
        previous=available(decimal_text(ratios[1])) if ratios[1] is not None else missing(),
        change_pct=compare(*ratios, applicable=period["comparison_applicable"]),
        current_coverage=coverage(), previous_coverage=coverage() if previous else None,
        provisional=False,
    )
    return values


def install(app: FastAPI) -> None:
    prefix = "/api/doxagent/v2/tickers/{ticker}/runtime"
    store, views, query, respond = (
        app.state.store,
        app.state.views,
        app.state.query,
        app.state.respond,
    )

    def require_case(ticker: str, identity: str, seq: int | None = None) -> dict:
        value = store.get("case", ticker, identity, seq)
        if value is None:
            raise ApiFailure("RESOURCE_NOT_FOUND", 404)
        return value

    @app.get(prefix + "/metrics")
    async def metrics(ticker: str, request: Request) -> Any:
        args = query(request, {"view_id"})
        view = views.get(request.state.principal.user_id, args.get("view_id", ""), ticker)
        if view["wire"]["page"] != "RUNTIME":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        values = runtime_metrics_data(store, ticker, view)
        return respond(request, "RuntimeMetrics", values, view_id=args["view_id"])

    @app.get(prefix + "/cases")
    async def cases(ticker: str, request: Request) -> Any:
        args = query(request, {"view_id", "limit", "cursor", "result", "source_id", "q"})
        owner = request.state.principal.user_id
        view = views.get(owner, args.get("view_id", ""), ticker)
        if view["wire"]["page"] != "RUNTIME":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        result = args.get("result")
        if result and result not in {
            "ARCHIVE",
            "EVENT_DISCOVERY",
            "BADCASE",
            "TRADE_INTENT",
            "TRADE_EXECUTION",
            "TRADE_NOT_EXECUTED",
            "FIRST_ROUND_TRADE",
            "POLICY_RELATED_EVENT",
            "SUSPECTED_DUPLICATE_HIT",
            "POLICY_HIT",
            "POLICY_RECALLED", "LONG_W3_DECISION", "W4_DROP",
            "FAILURE",
        }:
            raise ApiFailure("VALIDATION_FAILED", 422)
        period = view["wire"]["period"]
        days = period["current"]["trading_days"] if period and period["selected"] != "ALL" else None
        search = args.get("q", "").strip()
        if len(search) > 200:
            raise ApiFailure("VALIDATION_FAILED", 422)
        value = views.page(
            owner,
            "case",
            ticker,
            view=view,
            view_id=args["view_id"],
            days=days,
            limit=int(args.get("limit", 20)),
            cursor=args.get("cursor"),
            result=result,
            source_id=args.get("source_id"),
            **({"q": search} if search else {}),
        )
        return respond(request, "CaseSummaryPage", value, view_id=args["view_id"])

    @app.get(prefix + "/cases/{case_id}/attempts")
    async def attempts(ticker: str, case_id: str, request: Request) -> Any:
        args = query(request, {"node", "limit", "cursor", "view_id"})
        owner = request.state.principal.user_id
        view = views.get(owner, args["view_id"], ticker) if args.get("view_id") else None
        if view and view["wire"]["page"] != "RUNTIME":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        require_case(ticker, case_id, view["seq"] if view else None)
        if args.get("node") not in {"W1", "W2", "W3", "W4"}:
            raise ApiFailure("VALIDATION_FAILED", 422)
        value = views.page(
            request.state.principal.user_id,
            "attempt",
            ticker,
            view=view,
            view_id=args.get("view_id"),
            parent=case_id,
            route=args["node"],
            limit=int(args.get("limit", 20)),
            cursor=args.get("cursor"),
        )
        return respond(request, "ModelAttemptPage", value, view_id=args.get("view_id"))

    @app.get(prefix + "/cases/{case_id}/messages")
    async def messages(ticker: str, case_id: str, request: Request) -> Any:
        args = query(request, {"view_id", "limit", "cursor"})
        view = views.get(request.state.principal.user_id, args.get("view_id", ""), ticker)
        require_case(ticker, case_id, view["seq"])
        value = views.page(
            request.state.principal.user_id,
            "message",
            ticker,
            view=view,
            view_id=args["view_id"],
            parent=case_id,
            limit=int(args.get("limit", 20)),
            cursor=args.get("cursor"),
        )
        from .news_timeliness import message_update_states
        message_update_states(views.store,ticker,view['seq'],value['items'])
        return respond(request, "MessageSummaryPage", value, view_id=args["view_id"])

    @app.get(prefix + "/cases/{case_id}/candidates")
    async def candidates(ticker: str, case_id: str, request: Request) -> Any:
        args = query(request, {"limit", "cursor", "view_id", "originating_node"})
        if args.get("originating_node") not in (None, "W1_R3", "W3"):
            raise ApiFailure("VALIDATION_FAILED", 422)
        view = (
            views.get(request.state.principal.user_id, args["view_id"], ticker)
            if args.get("view_id")
            else None
        )
        if view and view["wire"]["page"] != "RUNTIME":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        require_case(ticker, case_id, view["seq"] if view else None)
        value = views.page(
            request.state.principal.user_id,
            "candidate",
            ticker,
            view=view,
            view_id=args.get("view_id"),
            parent=case_id,
            originating_node=args.get("originating_node"),
            limit=int(args.get("limit", 20)),
            cursor=args.get("cursor"),
        )
        return respond(request, "CandidatePage", value, view_id=args.get("view_id"))
