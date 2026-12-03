"""Control navigation, initialization progress and calendar endpoints."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from fastapi import FastAPI, Request

from doxagent.semantic_clock import boundary
from doxagent.v2_control.repository import mode_binding_in
from doxagent.v2_read.repository import instant

from .dto import available, coverage, missing
from .errors import ApiFailure
from .ib_gateway import GatewayMonitor


def graph_cases_metric(store, view, node="FAILURE", metric_id="failed_cases"):
    """Reuse deduplicated Runtime graph buckets at the frozen view watermark."""
    from decimal import Decimal
    from doxagent.v2_read.metrics import Metrics, compare, decimal_text
    from doxagent.v2_read.repository import encode

    period = view['wire']['period']
    days = period['current']['trading_days']
    previous = period['previous']['trading_days'] if period['previous'] else []
    totals = {}
    with store.connect() as db:
        for day, value in db.execute(
            "SELECT day,value FROM " + store.metric_table(view['seq'])
            + " WHERE metric='graph_cases' AND dimensions=? "
            "AND ticker IN (SELECT value FROM json_each(?)) "
            "AND day IN (SELECT value FROM json_each(?)) AND valid_from<=? "
            "AND (valid_to IS NULL OR valid_to>?)",
            (encode({'node':node}), json.dumps(view['tickers']),
             json.dumps(sorted(set(days + previous))), view['seq'], view['seq']),
        ):
            totals[day] = totals.get(day, Decimal(0)) + Decimal(value)
    current = sum((totals.get(day, Decimal(0)) for day in days), Decimal(0))
    prior = sum((totals.get(day, Decimal(0)) for day in previous), Decimal(0)) if previous else None
    service = Metrics(store)
    complete = service.complete('failed_cases', view['seq'], days)
    prior_complete = service.complete('failed_cases', view['seq'], previous)
    return {'metric_id':metric_id, 'unit':'COUNT',
            'current':available(decimal_text(current)) if complete or current else missing(),
            'previous':available(decimal_text(prior)) if prior is not None and prior_complete else missing(),
            'change_pct':compare(current, prior, applicable=complete and prior_complete),
            'current_coverage':coverage(complete=complete),
            'previous_coverage':coverage(complete=prior_complete) if previous else None,
            'provisional':False}


def failed_cases_metric(store, view):
    return graph_cases_metric(store, view)


def select_overview_tickers(store, view, after, limit, run_state=None, health=None):
    # Push frozen identity and filters into both branches before sorting/paging.
    where = "kind='ticker' AND id=ticker AND ticker IN (SELECT value FROM json_each(?)) AND ticker>? AND valid_from<=? AND (? IS NULL OR json_extract(payload,'$.run_state')=?) AND (? IS NULL OR json_extract(payload,'$.health')=?)"
    parameters = (json.dumps(view["tickers"]), after, view["seq"], run_state, run_state, health, health)
    with store.connect() as db:
        selected = [row[0] for row in db.execute(
            "SELECT ticker FROM (SELECT ticker FROM object_current INDEXED BY current_identity WHERE " + where +
            " UNION ALL SELECT ticker FROM " + store.history_table + " INDEXED BY history_recent WHERE " + where + " AND valid_to>?) ORDER BY ticker LIMIT ?",
            (*parameters, *parameters, view["seq"], limit),
        )]
    return selected


def measures(store, view, tickers, names, service=None):
    from doxagent.v2_read.metrics import Metrics

    period = view["wire"]["period"]
    previous = period["previous"]
    if service is None:
        service = Metrics(store)
        service.prime(names, tickers, view["seq"], [period["current"]["trading_days"], previous["trading_days"] if previous else []], distinct=("policy_hits",))
    return {
        name: service.metric(
            name,
            tickers,
            view["seq"],
            days=period["current"]["trading_days"],
            previous_days=previous["trading_days"] if previous else None,
            unit="USD" if name.endswith("pnl") or name == "api_token_cost" else "COUNT",
            distinct=name == "policy_hits",
        )
        for name in names
    }


def ticker_overview_data(store, view, selected):
    from .bus import aggregates_many
    from doxagent.v2_read.metrics import Metrics
    service = Metrics(store)
    period = view["wire"]["period"]
    service.prime(("policy_hits", "trade_executed", "trade_triggered", "messages", "api_token_cost"), selected, view["seq"],
                  [period["current"]["trading_days"], period["previous"]["trading_days"] if period["previous"] else []],
                  distinct=("policy_hits",))
    source_counts = aggregates_many(store, selected, view["seq"])
    states = store.batch_get([("ticker",ticker,ticker) for ticker in selected],view["seq"])
    initializations = store.batch_get([("initialization",ticker,states[("ticker",ticker,ticker)]["initialization_id"]) for ticker in selected if states[("ticker",ticker,ticker)]["initialization_id"]],view["seq"])
    latest_by_ticker = store.latest_messages_at(selected, view["seq"])
    activations = store.batch_get([("activation", ticker, "active") for ticker in selected], view["seq"])
    items = []
    for ticker in selected:
        state = states[("ticker",ticker,ticker)]
        latest = latest_by_ticker.get(ticker)
        initialization = (
            initializations.get(("initialization",ticker,state["initialization_id"]))
            if state["initialization_id"]
            else None
        )
        running_mode = (activations.get(("activation", ticker, "active")) or initialization or {}).get("running_mode", "FULL")
        items.append(
            {
                "state": state,
                **({"running_mode": "LIGHTWEIGHT"} if running_mode == "LIGHTWEIGHT" else {}),
                "last_standard_message_at": available(latest)
                if latest
                else missing(),
                "source_counts": source_counts[ticker][0],
                "metrics": measures(
                    store, view,
                    [ticker],
                    ("policy_hits", "trade_executed", "trade_triggered", "messages", "api_token_cost"),
                    service=service,
                ),
                "initialization": {
                    "state": "AVAILABLE" if initialization else "UNAVAILABLE",
                    "data": initialization,
                    "reason": None if initialization else "SOURCE_GAP",
                    "coverage": coverage(),
                }
                if state["initialization_incomplete"]
                else None,
            }
        )
    return items


def install(app: FastAPI) -> None:
    gateway = GatewayMonitor(app.state.control.journal)
    app.state.gateway_monitor = gateway
    from .openrouter_balance import OpenRouterBalanceMonitor
    app.state.openrouter_balance = OpenRouterBalanceMonitor()
    prefix = "/api/doxagent/v2"
    store, views, control = app.state.store, app.state.views, app.state.control
    query, respond = app.state.query, app.state.respond

    @app.get(prefix + '/overview/openrouter-balance')
    async def openrouter_balance(request: Request):
        query(request,set())
        data = await app.state.openrouter_balance.status()
        return respond(request,'OpenRouterBalance',data)

    def overview_view(request, args):
        view = views.get(request.state.principal.user_id, args.get("view_id", ""))
        if view["wire"]["page"] != "OVERVIEW":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        return view

    @app.get(prefix + "/overview/metrics")
    async def overview_metrics(request: Request):
        args = query(request, {"view_id"})
        view = overview_view(request, args)
        data = measures(
            store, view,
            view["tickers"],
            (
                "policy_hits",
                "trade_executed",
                "trade_triggered",
                "messages",
                "api_token_cost",
                "paper_realized_net_pnl",
                "live_realized_net_pnl",
            ),
        )
        data['failed_cases'] = failed_cases_metric(store, view)
        data['w3_entered'] = graph_cases_metric(store, view, 'W3', 'w3_entered')
        return respond(request, "OverviewMetrics", data, view_id=args["view_id"])

    @app.get(prefix + "/overview/tickers")
    async def overview_tickers(request: Request):
        args = query(request, {"view_id", "limit", "cursor", "run_state", "health"})
        view = overview_view(request, args)
        owner = request.state.principal.user_id
        try:
            limit = int(args.get("limit", 20))
            if not 1 <= limit <= 100:
                raise ValueError()
        except ValueError:
            raise ApiFailure("VALIDATION_FAILED", 422) from None
        run_state, health = args.get("run_state"), args.get("health")
        if run_state is not None and run_state not in {
            "INITIALIZING",
            "RUNNING",
            "PAUSED",
            "STOPPED",
        }:
            raise ApiFailure("VALIDATION_FAILED", 422)
        if health is not None and health not in {"NORMAL", "DEGRADED", "BLOCKED", "UNKNOWN"}:
            raise ApiFailure("VALIDATION_FAILED", 422)
        scope = f"overview:{args['view_id']}:{limit}:{run_state}:{health}"
        after = ""
        if args.get("cursor"):
            try:
                after = store.token(args["cursor"], owner, scope=scope)["after"]
            except TimeoutError:
                raise ApiFailure("CURSOR_EXPIRED", 410) from None
            except ValueError:
                raise ApiFailure("INVALID_CURSOR", 400) from None
        selected = select_overview_tickers(store, view, after, limit + 1, run_state, health)
        items = ticker_overview_data(store, view, selected[:limit])
        more = len(selected) > limit
        cursor = store.save_token(owner, scope, {"after": selected[limit - 1], "view_id": args["view_id"], "seq": view["seq"]}) if more else None
        return respond(
            request,
            "TickerOverviewPage",
            {
                "items": items,
                "limit": limit,
                "has_more": more,
                "next_cursor": cursor,
                "snapshot_id": args["view_id"],
            },
            view_id=args["view_id"],
        )

    @app.get(prefix + "/tickers")
    async def tickers(request: Request) -> Any:
        args = query(request, {"visibility", "limit", "cursor"})
        if args.get("visibility", "NAVIGATION") != "NAVIGATION":
            raise ApiFailure("VALIDATION_FAILED", 422)
        value = views.page(
            request.state.principal.user_id,
            "navigation",
            "",
            view=None,
            limit=int(args.get("limit", 20)),
            cursor=args.get("cursor"),
        )
        return respond(request, "TickerNavigationPage", value)

    @app.get(prefix + "/tickers/{ticker}/initializations/{initialization_id}")
    async def initialization(ticker: str, initialization_id: str, request: Request) -> Any:
        query(request, set())
        value = store.get("initialization", ticker, initialization_id)
        if value is None:
            raise ApiFailure("RESOURCE_NOT_FOUND", 404)
        state = control.get(ticker)
        if state:
            value["control_etag"] = '"' + str(state["revision"]) + '"'
            value["manual_resume_allowed"] &= not state["removed"]
        return respond(request, "InitializationProgress", value)

    @app.get(prefix + "/capabilities")
    async def capabilities(request: Request) -> Any:
        args = query(request, {"ticker"})
        ticker = args.get("ticker")
        # A production profile may be bound before the first START command.
        if ticker and not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,19}", ticker):
            raise ApiFailure("VALIDATION_FAILED", 422)
        with control.read() as db:
            bindings = {
                mode
                for mode in ("PAPER_TRADING", "LIVE_TRADING")
                if mode_binding_in(db, ticker or "", mode) is not None
            }
            heartbeat = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='v2_workers' AND key='control'"
            ).fetchone()
        import json
        from datetime import UTC

        fresh = bool(
            heartbeat
            and (
                datetime.now(UTC) - datetime.fromisoformat(json.loads(heartbeat[0])["heartbeat_at"])
            ).total_seconds()
            < 30
        )
        with control.read() as db:
            execution_workers = {
                row[0]: (
                    datetime.now(UTC) - datetime.fromisoformat(json.loads(row[1])["heartbeat_at"])
                ).total_seconds()
                < 30
                for row in db.execute(
                    "SELECT key,payload FROM runtime_values WHERE namespace='v2_workers' "
                    "AND key IN ('executor','delivery')"
                )
            }
        execution_ready = fresh and all(
            execution_workers.get(k, False) for k in ("executor", "delivery")
        )

        def capability(ok: bool, reason: str) -> dict[str, Any]:
            return {"available": ok, "reason": None if ok else reason, "message": None}

        with store.connect() as db:
            source_ready = {
                row[0]: not row[3]
                and row[1] >= row[2]
                and (datetime.now(UTC) - datetime.fromisoformat(row[4])).total_seconds() < 30
                for row in db.execute(
                    "SELECT source,checkpoint,head,error,checked_at FROM source_health"
                )
            }
            revenue_available = bool(db.execute("SELECT 1 FROM read_meta WHERE key='revenue_audit_v1'").fetchone())
        value = {
            "monitoring": capability(fresh, "CONTROL_WORKER_UNAVAILABLE"),
            "paper_trading": capability(
                execution_ready and "PAPER_TRADING" in bindings, "MODE_UNAVAILABLE"
            ),
            "live_trading": capability(
                execution_ready and "LIVE_TRADING" in bindings, "MODE_UNAVAILABLE"
            ),
            "revenue_audit": capability(
                revenue_available,
                "NOT_RELEASED",
            ),
            "message_stream": capability(
                source_ready.get("bus", False), "BUS_PROJECTION_UNAVAILABLE"
            ),
            "runtime_graph_stream": capability(
                source_ready.get("runtime", False), "GRAPH_PROJECTION_UNAVAILABLE"
            ),
        }
        return respond(request, "Capabilities", value)

    @app.get(prefix + "/calendar/trading-days")
    async def calendar(request: Request) -> Any:
        args = query(request, {"view_id", "start_day", "end_day", "limit", "cursor"})
        owner = request.state.principal.user_id
        view = views.get(owner, args.get("view_id", ""))
        try:
            start, end = date.fromisoformat(args["start_day"]), date.fromisoformat(args["end_day"])
            limit = int(args.get("limit", 20))
            if start > end or not 1 <= limit <= 100 or (end - start).days > 36600:
                raise ValueError("invalid range")
        except (ValueError, KeyError):
            raise ApiFailure("VALIDATION_FAILED", 422) from None
        scope = f"calendar:{args['view_id']}:{start}:{end}:{limit}"
        day = start
        if args.get("cursor"):
            try:
                day = date.fromisoformat(store.token(args["cursor"], owner, scope=scope)["day"])
            except TimeoutError:
                raise ApiFailure("CURSOR_EXPIRED", 410) from None
            except ValueError:
                raise ApiFailure("INVALID_CURSOR", 400) from None
        items = []
        while day <= end and len(items) <= limit:
            bounds = views.calendar.calendar.session_bounds(day)
            if bounds:
                items.append(
                    {
                        "day": str(day),
                        "start_at": instant(boundary(day)),
                        "end_at": instant(boundary(day + timedelta(days=1))),
                        "market_open_at": instant(bounds[0]),
                        "market_close_at": instant(bounds[1]),
                    }
                )
            day += timedelta(days=1)
        more = len(items) > limit
        cursor = store.save_token(owner, scope, {"day": items[-1]["day"], "view_id": args["view_id"], "seq": view["seq"]}) if more else None
        return respond(
            request,
            "TradingDayPage",
            {
                "items": items[:limit],
                "limit": limit,
                "has_more": more,
                "next_cursor": cursor,
                "snapshot_id": args["view_id"],
            },
            view_id=view["wire"]["view_id"],
        )

    @app.get(prefix + "/overview/gateway-status")
    @app.get(prefix + "/overview/status")
    async def overview_status(request: Request) -> Any:
        args = query(request, {"view_id"})
        view = views.get(request.state.principal.user_id, args.get("view_id", ""))
        if view["wire"]["page"] != "OVERVIEW":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        states = list(store.batch_get([("ticker",ticker,ticker) for ticker in view["tickers"]],view["seq"]).values())
        states = [
            s
            for s in states
            if s
            and s["run_state"] == "RUNNING"
            and not s["initialization_incomplete"]
            and not s["removed"]
        ]
        return respond(
            request,
            "OverviewStatus",
            {
                "clock": view["wire"]["clock"],
                "normal_tickers": available(
                    sum(s["health"] in {"NORMAL", "DEGRADED"} for s in states)
                ),
                "blocked_tickers": available(sum(s["health"] == "BLOCKED" for s in states if s)),
                **((getattr(app.state, "gateway_override", None) or await gateway.status())
                   if request.url.path.endswith("/gateway-status") else {}),
            },
            view_id=args["view_id"],
            resource_coverage=coverage(
                complete=all(s["health"] != "UNKNOWN" for s in states),
                count=sum(s["health"] != "UNKNOWN" for s in states),
                reasons=["HEALTH_UNKNOWN"] if any(s["health"] == "UNKNOWN" for s in states) else [],
            ),
        )
