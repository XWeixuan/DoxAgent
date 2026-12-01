"""Read-only Bus status joins, with no inference from cumulative poll counters."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Request

from doxagent.message_bus_v2.schema import SourceActivationWindow, TickerSourceBinding
from doxagent.v2_read.repository import instant

from .dto import available, coverage, missing, validate
from .errors import ApiFailure
from .news_timeliness import poll_cadence, poll_window


def source_status(store, binding, seq, view, cadences=None, *, live_states=None, source=None, ticker_state=None):
    native = TickerSourceBinding.model_validate(binding)
    source = source if source is not None else store.get("native:source_definitions", "", native.source_id, seq)
    if source is None:
        raise ApiFailure("SOURCE_GAP", 503, retryable=True)
    from doxagent.message_bus_v2.collection_plane.observability import binding_states
    live=live_states if live_states is not None else binding_states([native.ticker])
    poll = live.get(native.binding_id) if live is not None else None
    if poll is None:
        poll = store.get("native:poll_states", native.ticker, native.binding_id, seq) or {}
    checkpoints = [poll.get('checkpoint',{}),*[value.get('checkpoint',{})
        for unit,value in poll.get('units',{}).items() if not unit.startswith('TAIL:')]]
    ticker = ticker_state if ticker_state is not None else (store.get("ticker", native.ticker, native.ticker, seq) or {})
    status = poll.get("status", "never_polled")
    enabled = native.enabled and native.polling.enabled and source["enabled"]
    # Stopping collection is a control decision, not a failed publisher request.
    # Keep the original attempt and error in the acquisition ledger for audit.
    suspended = not enabled or ticker.get("run_state") != "RUNNING"
    control_stop = (poll.get("last_error_code") or "").startswith("COLLECTION_")
    if suspended or control_stop or poll.get("collection_active") is False:
        status = "disabled"
    health = (
        "EXCLUDED"
        if suspended or status in {"never_polled", "disabled"}
        else "NORMAL"
        if status == "succeeded"
        else "ABNORMAL"
    )
    deferred = (poll.get("last_error_code") or "").startswith("SOURCE_DEFERRED:")
    if deferred and enabled and not suspended:
        health = "ABNORMAL"
    due = poll.get("target_due_at")
    activation=source.get('default_parameters',{}).get('activation_window')
    now = datetime.now(UTC) if live is not None else datetime.fromisoformat(view["as_of"])
    countdown = "SCHEDULED" if due else "UNKNOWN"
    if not native.enabled or not source["enabled"]:
        countdown = "DISABLED"
    elif not native.polling.enabled or ticker.get("run_state") != "RUNNING":
        countdown = "PAUSED"
    elif not native.polling.active_at(now) or (
        activation and not SourceActivationWindow.model_validate(activation).contains(now)
    ):
        countdown = "WINDOW_CLOSED"
    elif (native.source_id not in {"corporate_ir_press_releases", "sec_edgar"}
          and not activation
          and poll.get('collection_active') is not True
          and (view['wire']['clock']['session']['value']=='CLOSED_SLEEP'
               or view['wire']['clock'].get('is_trading_day',{}).get('value') is False)):
        countdown = "CLOSED_SLEEP"

    def observed(key, transform=lambda value: value):
        return available(transform(poll[key])) if poll.get(key) is not None else missing()

    return validate(
        "SourceStatus",
        {
            "extra_relevance_configured": getattr(native, 'extra_relevance', None) is not None,
            **({'collection_observed_at':instant(datetime.fromisoformat(poll['collection_observed_at'])),
                'collection_state_source':'ACQUISITION_LEDGER'} if poll.get('collection_observed_at') else {}),
            **({"cadence":cadences.get(native.binding_id)} if cadences and native.binding_id in cadences else {}),
            "internal_endpoints": [
                {"endpoint_id":s["endpoint_id"],"name":s["display_name"],"url":s["entry_url"],
                 "method":s.get("method_used") or "HTTP", "status":s["status"],
                 "last_success_at":instant(datetime.fromisoformat(s["last_success_at"])) if s.get("last_success_at") else None,
                 "last_attempt_at":instant(datetime.fromisoformat(s["last_attempt_at"])) if s.get("last_attempt_at") else None,
                 "next_target_at":instant(datetime.fromisoformat(s["next_due_at"])) if s.get("next_due_at") else None,
                 "latency_ms":s.get("latency_ms",0),"http_status":s.get("http_status"),
                 "error":s.get("last_error_message")}
                for s in (poll.get("checkpoint",{}).get("ir_endpoints") or [])
            ],
            "source": {
                "source_id": native.source_id,
                "binding_id": native.binding_id,
                "name": source["display_name"],
                "kind": source["kind"],
            },
            "binding_version": native.version,
            "source_version": source["version"],
            "publication_mode": native.streaming.publication_mode.value,
            "enabled": native.enabled,
            "global_enabled": source["enabled"],
            "poll_status": status,
            "health_group": health,
            "last_success_at": observed(
                "last_success_at", lambda value: instant(datetime.fromisoformat(value))
            ),
            "last_published_count": observed("last_standard_revision_count"),
            "last_poll_latency_seconds": observed("last_latency_ms", lambda value: value / 1000),
            "coverage_state":poll.get("last_window_coverage","UNKNOWN"),
            "pending_query_count":poll.get('projection_counts',{}).get('pending_query_count',len({key for cp in checkpoints for key,q in cp.get('queries',{}).items() if not q.get('done',False)})),
            "pending_timestamp_count":poll.get('projection_counts',{}).get('pending_timestamp_count',len({r['link'] for cp in checkpoints for r in cp.get('pending_timestamp_rows',[])})),
            "stage_timings_ms":poll.get("last_stage_timings",{}),
            "capture_age_seconds": max(0,(now-datetime.fromisoformat(poll["last_capture_at"])).total_seconds()) if poll.get("last_capture_at") else None,
            "capture_to_first_intake_seconds": max(0,(datetime.fromisoformat(poll["last_first_intake_at"])-datetime.fromisoformat(poll["last_first_capture_at"])).total_seconds()) if poll.get("last_first_intake_at") and poll.get("last_first_capture_at") else None,
            "current_error": ApiFailure(
                poll["last_error_code"], retryable=deferred
            ).payload(native.binding_id)["error"]
            if poll.get("last_error_code") and not suspended and not control_stop
               and poll.get("collection_active") is not False
            else None,
            "target_interval_seconds": native.polling.target_interval_seconds,
            "active_windows": [
                window.model_dump(mode="json") for window in native.polling.active_windows
            ],
            "next_target_at": available(instant(datetime.fromisoformat(due)))
            if due and countdown == "SCHEDULED"
            else missing(),
            "countdown_state": countdown,
        },
    )


def aggregates_many(store, tickers, seq):
    """Bounded scalar reads avoid materializing all poll histories for a JOIN."""
    columns = "ticker,id,source_id,json_extract(payload,'$.enabled'),json_extract(payload,'$.polling.enabled')"
    where = "kind='native:ticker_source_bindings' AND ticker IN (SELECT value FROM json_each(?)) AND valid_from<=? AND json_extract(payload,'$.tombstoned_at') IS NULL"
    with store.connect() as db:
        bindings = db.execute("SELECT " + columns + " FROM object_current WHERE " + where +
                              " UNION ALL SELECT " + columns + " FROM objects WHERE " + where + " AND valid_to>?",
                              (json.dumps(tickers), seq, json.dumps(tickers), seq, seq)).fetchall()
    source_ids = sorted({("", row[2]) for row in bindings})
    poll_ids = [(row[0], row[1]) for row in bindings]
    sources, polls = {}, {}
    for offset in range(0, len(source_ids), 500):
        sources.update({row[1]: row[2] for row in store.source_scalars("native:source_definitions", source_ids[offset:offset + 500], seq)})
    for offset in range(0, len(poll_ids), 500):
        polls.update({(row[0], row[1]): (row[2], row[3]) for row in store.source_scalars("native:poll_states", poll_ids[offset:offset + 500], seq)})
    totals = {ticker: [0, 0, 0, []] for ticker in tickers}
    from doxagent.message_bus_v2.collection_plane.observability import binding_states
    live=binding_states(tickers)
    if live is not None:
        polls={(ticker,identity):(live[identity].get('status','never_polled'),live[identity].get('last_latency_ms'))
               for ticker,identity,*_ in bindings if identity in live}
    for ticker, identity, source, enabled, poll_enabled in bindings:
        value = totals[ticker]
        value[0] += source not in sources
        if not (enabled and poll_enabled and sources.get(source)):
            continue
        status, latency = polls.get((ticker, identity), ("never_polled", None))
        value[1] += status == "succeeded"
        value[2] += status in {"partial", "failed"}
        if status in {"succeeded", "partial", "failed"} and latency is not None:
            value[3].append(latency)
    return {ticker: (
        {"normal": missing("SOURCE_GAP") if gaps else available(normal),
         "abnormal": missing("SOURCE_GAP") if gaps else available(abnormal)},
        available(sum(latencies) / len(latencies) / 1000) if latencies else missing(),
        len(latencies),
    ) for ticker, (gaps, normal, abnormal, latencies) in totals.items()}


def aggregates(store, ticker, seq):
    return aggregates_many(store, [ticker], seq)[ticker]


def install(app: FastAPI):
    prefix = "/api/doxagent/v2/tickers/{ticker}/message-bus"
    store, views = app.state.store, app.state.views

    def context(request, ticker, args):
        view = views.get(request.state.principal.user_id, args.get("view_id", ""), ticker)
        if view["wire"]["page"] != "MESSAGE_BUS":
            raise ApiFailure("SCOPE_MISMATCH", 400)
        return view

    @app.get(prefix + '/dashboard')
    async def dashboard(ticker: str, request: Request):
        from .bus_dashboard import dashboard_data
        from .streaming import MessageStreams
        args = app.state.query(request, {'view_id','source_id','source_kind'})
        view = context(request,ticker,args)
        MessageStreams(store,views).filters(args,view)
        data = dashboard_data(store,ticker,view,args)
        # data.coverage is a polling ratio, not the HTTP Resource's Coverage.
        return app.state.respond(request,'BusDashboard',data,view_id=args['view_id'],
                                 resource_coverage=coverage(complete=True))

    @app.get(prefix + "/metrics")
    async def metrics(ticker: str, request: Request):
        from .bus_metrics import metrics as calculate
        from .streaming import MessageStreams

        args = app.state.query(request, {"view_id", "source_kind", "source_id", "route", "q"})
        view = context(request, ticker, args)
        filters = MessageStreams(store, views).filters(args, view)
        data = calculate(store, ticker, view, filters)
        return app.state.respond(request, "BusMetrics", data, view_id=args["view_id"])

    @app.get(prefix + "/sources")
    async def sources(ticker: str, request: Request):
        args = app.state.query(request, {"view_id", "limit", "cursor", "diagnostics", "today_counts"})
        view = context(request, ticker, args)
        page = views.page(
            request.state.principal.user_id,
            "native:ticker_source_bindings",
            ticker,
            view=view,
            view_id=args["view_id"],
            live_bindings=True,
            limit=int(args.get("limit", 20)),
            cursor=args.get("cursor"),
        )
        until = datetime.fromisoformat(view['as_of'])
        cadences = poll_cadence(store,ticker,view['seq'],until-timedelta(minutes=30),until,by_binding=True) if args.get('diagnostics') == 'true' else None
        page["items"] = [source_status(store,binding,view["seq"],view,cadences) for binding in page["items"]]
        if args.get('today_counts') == 'true':
            from .bus_metrics import source_counts_today
            today = source_counts_today(store,ticker,view['seq'],view['wire']['clock']['semantic_day'])
            for item in page['items']:
                item['published_today'] = today.get(item['source']['source_id'], available(0)) if today is not None else missing()
        return app.state.respond(request, "SourceStatusPage", page, view_id=args["view_id"])

    @app.get(prefix + "/status")
    async def status(ticker: str, request: Request):
        args = app.state.query(request, {"view_id", "diagnostics"})
        view = context(request, ticker, args)
        state = store.get("ticker", ticker, ticker, view["seq"])
        native = store.get("native:ticker_monitoring_states", ticker, ticker, view["seq"]) or {}
        started = native.get("continuous_run_started_at")
        counts, latency, samples = aggregates(store, ticker, view["seq"])
        running = state["run_state"] == "RUNNING" and native.get("status") == "running"
        data = {
            "run_state": state["run_state"],
            "source_counts": counts,
            "continuous_run_started_at": available(instant(datetime.fromisoformat(started)))
            if running and started
            else missing(),
            "continuous_run_seconds": available(
                max(
                    0,
                    (
                        datetime.fromisoformat(view["as_of"]) - datetime.fromisoformat(started)
                    ).total_seconds(),
                )
            )
            if running and started
            else missing(),
            "average_poll_latency_seconds": latency,
            "latency_sample_count": samples,
            **({"timeliness": poll_window(store,ticker,view["seq"],view["as_of"])} if args.get('diagnostics') == 'true' else {}),
        }
        return app.state.respond(request, "BusStatus", data, view_id=args["view_id"])
