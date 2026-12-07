"""Drain original obligations into normal owners, without replay or new identities."""

from datetime import datetime


def migrate(owner, ticker, *, identity=None):
    journal = owner.journal
    with journal.transaction(write=False) as db:
        rows = db.execute(
            "SELECT id FROM runtime_tasks WHERE ticker=? AND kind='CASE' AND phase IS NULL "
            "AND status IN ('PENDING','RUNNING') AND json_extract(inputs,'$.mode')='CLOSED' "
            "AND (lease_until IS NULL OR lease_until<=?) "
            + ("AND id=? " if identity else "")
            + "ORDER BY id LIMIT 50",
            (ticker, journal.clock().isoformat(), *((identity,) if identity else ())),
        ).fetchall()
    for row in rows:
        task = journal.get_task(row[0])
        source = task["inputs"]["source"]
        case = owner.runtime.repository.get_case_by_source(source["source_message_id"])
        parent = task["inputs"].get("sweep_id")
        bundle = journal.get("sweep_bundle", parent) if parent else None
        if (case and str(case.running_mode) != "LIGHTWEIGHT") or (
            bundle and bundle.get("inputs", {}).get("running_mode") == "FULL"
        ):
            continue  # Frozen FULL obligations retain their own decoder and owner.
        from .schema import SourceMessageEnvelope

        inputs = owner._case_task_inputs(
            SourceMessageEnvelope.model_validate(source),
            task["inputs"].get("stream_offset"),
            datetime.fromisoformat(task["inputs"]["admitted_at"]),
        )
        inputs["legacy_sweep_id"] = parent
        # Original CLOSED work remains analysis-only even if its capture belongs
        # to an already expired/ambiguous historical cycle.
        inputs["mode"] = "CLOSED"
        inputs["closed235"] = True
        if case:
            started = (
                case.w1_final is not None
                or journal.get("round_inputs", f"{case.case_id}:W1:R1") is not None
                or any(
                    turn.lane == "W1" for turn in owner.runtime.repository.list_turns(case.case_id)
                )
            )
            case.frozen_inputs.update(
                closed235=True, fact_context235=True, w1_context235_ready=started
            )
            case.closed_cycle_id = inputs["closed_cycle_id"]
            owner.runtime.repository.save_case(case)
        prepared = journal.content.encode(inputs)
        with journal.transaction() as db:
            db.execute(
                "UPDATE runtime_tasks SET inputs=?,phase='W4',status='PENDING',"
                "owner=NULL,lease_until=NULL WHERE id=? AND phase IS NULL "
                "AND (lease_until IS NULL OR lease_until<=?)",
                (prepared, task["id"], journal.clock().isoformat()),
            )
    # Future old producers must not open a second maintenance/selection system.
    # HELD administrative records and paid/in-flight maintenance are untouched.
    if identity:
        return
    _adopt_candidates(owner, ticker)
    with journal.transaction() as db:
        db.execute(
            "UPDATE runtime_tasks SET status='FAILED',receipt=json_set(receipt,"
            "'$.administrative_reason','REPLACED_BY_MARKET_PERIOD_235') "
            "WHERE ticker=? AND status='PENDING' AND receipt='{}' AND "
            "((kind='SELECTION' AND json_extract(inputs,'$.closed235') IS NULL) OR "
            "(kind='MAINTENANCE' AND json_extract(inputs,'$.period235') IS NULL "
            "AND json_extract(inputs,'$.scope') IN ('SWEEP','DAILY'))) ",
            (ticker,),
        )


def _adopt_candidates(owner, ticker):
    import json

    from doxagent.market_clock import MarketClock

    from .journal import encode

    journal = owner.journal
    with journal.transaction(write=False) as db:
        values = [
            json.loads(row[0])
            for row in db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='candidates' "
                "AND json_extract(payload,'$.ticker')=? "
                "AND json_extract(payload,'$.status')='PENDING' "
                "AND COALESCE(json_extract(payload,'$.closed_cycle_id'),'') NOT LIKE 'closed:%'",
                (ticker,),
            )
        ]
    for value in values:
        case = owner.runtime.repository.get_case(value["case_id"])
        if not case or str(case.running_mode) != "LIGHTWEIGHT":
            continue
        context = case.source.admission_context
        origin = (context.observed_at if context else None) or case.source.message_bus_event_time
        cycle = MarketClock(owner.calendar).closed_cycle(origin)
        if not cycle:
            value["status"] = "EXPIRED_CYCLE"
        else:
            value["closed_cycle_id"] = cycle.identity
            if datetime.fromisoformat(value["created_at"]) >= cycle.selection_at:
                value["status"] = "DISCARDED_CUTOFF"
            case.closed_cycle_id = cycle.identity
            case.frozen_inputs["closed235"] = True
            owner.runtime.repository.save_case(case)
        with journal.transaction() as db:
            db.execute(
                "UPDATE runtime_values SET payload=? WHERE namespace='candidates' AND key=? "
                "AND json_extract(payload,'$.status')='PENDING'",
                (encode(value), value["candidate_id"]),
            )
