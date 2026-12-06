"""Bounded read-model queries for discovery cohorts and actual poll windows."""

import json
from datetime import date, datetime, timedelta

from doxagent.semantic_clock import boundary, semantic_day


def message_update_states(store,ticker,seq,messages):
    """Page-bounded identity reads at the view watermark; no check-state writes."""
    if not messages:return messages
    from doxagent.v2_read.repository import instant
    # Drive each lookup from this page's identities. A snapshot JOIN may scan
    # all standard-message revisions even though a page has at most 100 rows.
    from doxagent.v2_read.serving_schema import history_relation

    with store.connect() as db:
        def lookup(kind, scope, identities):
            found = {}
            for table in ("object_current", history_relation(db)):
                missing = sorted(set(identities) - found.keys())
                if not missing:
                    break
                history = " AND o.valid_to>?" if table != "object_current" else ""
                rows = db.execute(
                    "SELECT o.id,o.payload FROM json_each(?) q CROSS JOIN " + table + " o "
                    "ON o.kind=? AND o.ticker=? AND o.id=q.value "
                    "WHERE o.valid_from<=?" + history,
                    [json.dumps(missing), kind, scope, seq, *([seq] if history else [])],
                ).fetchall()
                found.update((identity, json.loads(payload)) for identity, payload in rows)
            return found

        standard = lookup("native:standard_messages", ticker,
                          [v["standard_message_id"] for v in messages])
        articles = lookup("native:live_articles", "",
                          [v["live_article_key"] for v in standard.values() if v.get("live_article_key")])
    states = {identity: articles[value["live_article_key"]] for identity, value in standard.items()
              if value.get("live_article_key") in articles}
    for message in messages:
        state=states.get(message['standard_message_id'])
        if state:
            message['content_update']={**message['content_update'],
                'pending':state['state'] in {'FETCH_DUE','FETCHING','COMMIT_DUE'},
                'last_error':state.get('last_error'),
                'last_checked_at':instant(datetime.fromisoformat(state['checked_at'])) if state.get('checked_at') else None,
                'body_acquired_at':instant(datetime.fromisoformat(state['acquired_at'])) if state.get('acquired_at') else None}
    return messages


def body_cohort(store, ticker, seq, filters, days):
    table = store.snapshot_table(seq)
    where = [
        "o.kind='article_observation'",
        "o.ticker=?",
        "o.valid_from<=?",
        "(o.valid_to IS NULL OR o.valid_to>?)",
    ]
    args = [ticker, seq, seq]
    if days is not None:
        if not days:
            where.append("0")
        else:
            where.extend(
                [
                    "json_extract(b.payload,'$.first_observed_at')>=?",
                    "json_extract(b.payload,'$.first_observed_at')<?",
                ]
            )
            args.extend(
                [
                    boundary(date.fromisoformat(min(days))).isoformat(),
                    boundary(date.fromisoformat(max(days)) + timedelta(days=1)).isoformat(),
                ]
            )
    if filters.get("source_id"):
        where.append("o.source_id=?")
        args.append(filters["source_id"])
    if filters.get("q"):
        where.append("(instr(o.search_text,?)>0 OR instr(lower(json_extract(b.payload,'$.title')),?)>0)")
        args.extend([filters["q"].casefold()]*2)
    if filters.get("source_kind"):
        where.append(
            f"EXISTS(SELECT 1 FROM {table} s WHERE s.kind='native:source_definitions' AND s.id=o.source_id AND s.valid_from<=? AND (s.valid_to IS NULL OR s.valid_to>?) AND json_extract(s.payload,'$.kind')=?)"
        )
        args.extend([seq, seq, filters["source_kind"]])
    # Article canonical identity defines the denominator, including failures never published.
    with store.connect() as db:
        rows = db.execute(
            f"SELECT DISTINCT o.parent,b.payload FROM {table} o JOIN {table} b "
            "ON b.kind='native:article_body_results' AND b.ticker='' AND b.id=o.parent "
            "AND b.valid_from<=? AND (b.valid_to IS NULL OR b.valid_to>?) WHERE "
            + " AND ".join(where),
            [seq, seq, *args],
        ).fetchall()
    unique = {}
    with store.connect() as db:
        aliases=dict(db.execute(f"SELECT id,parent FROM {table} WHERE kind='article_alias' AND ticker='' "
            "AND valid_from<=? AND (valid_to IS NULL OR valid_to>?) AND id IN (SELECT value FROM json_each(?))",
            (seq,seq,json.dumps([r[0] for r in rows]))))
    for key, payload in rows:
        value = json.loads(payload)
        if not value.get("eligible", True) or value.get("legacy_result"):
            continue
        day = semantic_day(datetime.fromisoformat(value["first_observed_at"])).isoformat()
        if days is None or day in days:
            key=aliases.get(key,key)
            if key not in unique or value.get('live'):
                unique[key] = value
    full = sum(v.get("outcome") in {"FULL", "SHORT_FULL"} for v in unique.values())
    pending = sum(v.get("status") == "PENDING" for v in unique.values())
    initial_full=sum(v.get('initial_outcome') in {'FULL','SHORT_FULL'} for v in unique.values())
    initial_pending=sum(not v.get('initial_result_at') and v.get('status')=='PENDING' for v in unique.values())
    initial_known=sum(bool(v.get('initial_result_at')) for v in unique.values())
    initial_unknown=len(unique)-initial_known-initial_pending
    with store.connect() as db:
        from doxagent.v2_read.serving_schema import history_relation
        attempts=[0,0,0]
        for relation in ('object_current',history_relation(db)):
            history = ' AND valid_to>?' if relation!='object_current' else ''
            values = db.execute(
                "SELECT coalesce(sum(json_extract(payload,'$.network_attempted')),0),"
                "coalesce(sum(json_extract(payload,'$.network_attempted') AND "
                "json_extract(payload,'$.succeeded')),0),"
                "coalesce(sum(json_extract(payload,'$.cache_reused')),0) FROM "+relation+
                " WHERE kind='body_attempt' AND ticker=? AND valid_from<=? "
                "AND json_extract(payload,'$.body_result_key') IN "
                "(SELECT value FROM json_each(?))"+history,
                [ticker,seq,json.dumps(sorted(set(unique)|{key for key,_ in rows if aliases.get(key,key) in unique})),*([seq] if history else [])]
            ).fetchone()
            attempts=[a+b for a,b in zip(attempts,values)]
    return {
        "total": len(unique),
        "full": full,
        "pending": pending,
        "failed": len(unique) - full - pending,
        "ratio": full / len(unique) if unique else None,
        "network_attempts": attempts[0]+sum(v.get("fetch_total",0) for v in unique.values()),
        "network_succeeded": attempts[1]+sum(v.get("full_total",0) for v in unique.values()),
        "cache_reuses": attempts[2]+sum(v.get("cache_total",0) for v in unique.values()),
        "basis": "FIRST_OBSERVED_ARTICLE",
        "initial": {'full':initial_full,'pending':initial_pending,
            'failed':initial_known-initial_full,'unknown':initial_unknown,
            'ratio':initial_full/(initial_known+initial_pending) if initial_known+initial_pending else None},
        "legacy_excluded": True,
    }


def poll_window(store, ticker, seq, as_of):
    until = datetime.fromisoformat(as_of)
    since = until - timedelta(minutes=30)
    result = poll_cadence(store, ticker, seq, since, until)
    # Legacy successful-poll averages are retired; cadence retains every due slot.
    return {"cadence": result, "window_seconds": 1800, "samples": result["fresh_cycles"],
            "mean_seconds": None, "p95_seconds": None, "deferred": result["deferred"],
            "failed": result["failed"], "sample_limit_reached": result["sample_limit_reached"]}


def poll_cadence(store, ticker, seq, since, until, binding_id=None, *, by_binding=False):
    from doxagent.message_bus_v2.collection_plane.observability import window,store_from_environment
    if store_from_environment() is not None:
        from datetime import UTC
        duration=until-since
        until=datetime.now(UTC);since=until-duration
    live=window(ticker,since,until,binding_id,by_binding=by_binding)
    if live is not None:
        if by_binding:
            return {bid:_cadence_summary(result,receipts,False) for bid,(result,receipts) in live.items()}
        return _cadence_summary(live[0],live[1],False)
    from doxagent.message_bus_v2.cadence import cadence

    table = store.snapshot_table(seq)
    args = [ticker, seq, seq]
    where = "ticker=? AND valid_from<=? AND (valid_to IS NULL OR valid_to>?)"
    if binding_id:
        where += " AND json_extract(payload,'$.binding_id')=?"
        args.append(binding_id)
    with store.connect() as db:
        schedules = db.execute(
            f"SELECT payload FROM {table} WHERE kind='poll_schedule' AND "
            + where
            + " ORDER BY valid_from DESC LIMIT 4000",
            args,
        ).fetchall()
        # Physical branches avoid materializing the entire technical ledger at
        # a pinned watermark. Time is read from native scalars, including rows
        # written before the poll projector's sort metadata was corrected.
        from doxagent.v2_read.serving_schema import history_relation
        relations = ['object_current',history_relation(db)]
        def recent(kind):
            rows=[]
            for relation in relations:
                rows.extend(db.execute(
                    f"SELECT payload,valid_from FROM {relation} WHERE kind=? AND "+where+
                    " AND kind IN ('native:poll_runs','native:poll_captures')"
                    " AND coalesce(json_extract(payload,'$.dispatch_at'),json_extract(payload,'$.observed_at'))>=?"
                    " AND coalesce(json_extract(payload,'$.dispatch_at'),json_extract(payload,'$.observed_at'))<=?"
                    " ORDER BY coalesce(json_extract(payload,'$.dispatch_at'),json_extract(payload,'$.observed_at')) DESC LIMIT 16000",
                    [kind,*args,since.isoformat(),until.isoformat()]).fetchall())
            return sorted(rows,key=lambda row: row[1],reverse=True)[:16000]
        runs=recent('native:poll_runs')
        captures=recent('native:poll_captures')
    capture_rows = [json.loads(r[0]) for r in captures]
    run_rows = [json.loads(r[0]) for r in [*schedules, *runs]]
    limited = len(runs) >= 16000 or len(captures) >= 16000 or len(schedules) >= 4000
    if by_binding:
        from collections import defaultdict

        grouped = defaultdict(lambda: [[], []])
        for row in run_rows:
            grouped[row["binding_id"]][0].append(row)
        for row in capture_rows:
            grouped[row["binding_id"]][1].append(row)
        return {
            key: _cadence_summary(cadence(r, c, since, until), c, limited)
            for key, (r, c) in grouped.items()
        }
    return _cadence_summary(cadence(run_rows, capture_rows, since, until), capture_rows, limited)


def _cadence_summary(result, capture_rows, limited):
    if result.get('metric_version') == 3:
        return dict(expected_cycles=None, fresh_cycles=None, pending_cycles=None, settled_cycles=None,
            pending_intake_candidates=None, failed_intake_candidates=None, missing_cycles=None, coverage=None,
            max_gap_seconds=None, gap_mean_seconds=None, gap_p95_seconds=None, deferred=None, failed=None,
            worst_request_p95_seconds=None, units=None, eligibility_unknown=None, sample_limit_reached=False,
            metric_version=3, basis='HOURLY_CURRENT_V3', unavailable='RAW_CADENCE_RETIRED')
    gaps = [
        u["fresh_gap_seconds"]["max"]
        for u in result["units"]
        if u["fresh_gap_seconds"]["max"] is not None
    ]
    late = [
        u["request_late_seconds"]["p95"]
        for u in result["units"]
        if u["request_late_seconds"]["p95"] is not None
    ]
    return {
        "expected_cycles": result["expected_cycles"],
        "fresh_cycles": result["fresh_cycles"],
        "pending_cycles":result['pending_cycles'],
        "settled_cycles":result['settled_cycles'],
        "pending_intake_candidates": sum(
            max(0, r["message_count"] - r["intake_position"])
            for r in capture_rows
            if r["status"] in {"PENDING", "RUNNING"}
        ),
        "failed_intake_candidates": sum(
            max(0, r["message_count"] - r["intake_position"])
            for r in capture_rows
            if r["status"] == "FAILED"
        ),
        "missing_cycles": result["missing_cycles"],
        "coverage": result["coverage"],
        "max_gap_seconds": max(gaps) if gaps else None,
        "gap_mean_seconds": result["fresh_gap_seconds"]["mean"],
        "gap_p95_seconds": result["fresh_gap_seconds"]["p95"],
        "deferred": sum(u["statuses"].get("DEFERRED", 0) for u in result["units"]),
        "failed": sum(
            u["statuses"].get("FAILED", 0) + u["statuses"].get("CANCELLED", 0) + u["statuses"].get("ABANDONED_GENERATION",0)
            for u in result["units"]
        ),
        "worst_request_p95_seconds": max(late) if late else None,
        "units": len(result["units"]),
        "eligibility_unknown": result["eligibility_unknown"],
        "sample_limit_reached": limited,
    }
