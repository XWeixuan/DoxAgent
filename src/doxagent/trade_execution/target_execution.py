"""Event-driven V2 entry transitions, sharing the V1 writer, ledger and scheduler."""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import nullcontext
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from doxagent.control_io import read_io
from doxagent.persistent_runtime_v2.journal import encode

from . import groups
from .data_session import MarketDataUnavailable
from .ibkr_session import IbkrSession
from .ownership import PositionReconcilePending
from .portfolio import margin_denial
from .recovery import SnapshotChanged, storage_busy
from .recovery import ENTRY_ABANDONED, ENTRY_FAILURE_LIMIT
from .strategy import decimal, valid_quote_side

if TYPE_CHECKING:
    from .executor import Executor


def note(ctx, event, **values):
    import logging
    logging.getLogger("doxagent.trade_execution.ibkr_session").info(
        "v2_%s job=%s %s", event, ctx["job"]["id"], values
    )


def entry_timing(ctx, order, generation, timing):
    # Keep formatting and the log sink outside the shared issue lock.
    start = timing["start"]
    note(ctx, "entry", order=order, generation=generation, start_mono=str(round(start, 6)), **{
        k: round((v - start) * 1000, 3) if type(v) is float and k != "age_ms" else v
        for k, v in timing.items()
    })


async def inputs(executor: Executor, ctx, group, profile, broker):
    job = ctx["job"]
    reader = executor.market_data(profile, group["profile_revision"])
    venue = executor.sessions.venue(executor.journal.clock())
    owner = "target:" + job["id"]
    phases = ctx.setdefault("timing", {})
    phases["inputs"] = time.monotonic()
    cached = broker.cached_terms(job["traded_ticker"], venue) if isinstance(broker, IbkrSession) else None
    if not cached:
        await read_io(broker.connect)
    phases["connected"] = time.monotonic()
    loop = asyncio.get_running_loop()

    async def prices():
        try:
            c = cached[0] if cached else await read_io(broker.contract, job["traded_ticker"], venue)
        except ValueError:
            c = None
        if not c or executor.sessions.classify(executor.journal.clock(), c) == "CLOSED":
            alt = "EARLY" if venue == "SMART" else "SMART"
            try:
                other = await read_io(broker.contract, job["traded_ticker"], alt)
                if executor.sessions.classify(executor.journal.clock(), other) != "CLOSED":
                    c = other
            except (ValueError, RuntimeError, TimeoutError):
                pass
        if not c:
            raise MarketDataUnavailable("CONTRACT_NOT_AVAILABLE", scope="contract")
        phases["contract"] = time.monotonic()
        hot = cached and c is cached[0]
        phases["terms_hit"] = bool(hot)
        rules_task = None if hot else asyncio.create_task(read_io(broker.market_rules, c))
        try:
            if hasattr(reader, "subscribe_quote"):
                attach = getattr(reader, "attach_resident", None)
                phases["resident"] = bool(attach and attach(c, owner))
                if not phases["resident"]:
                    await read_io(reader.subscribe_quote, c, owner)
                    phases["subscribed"] = time.monotonic()
                if executor.targets.get(job["id"]) is not ctx:
                    reader.release_quote(c, owner)
                    return
                ctx["leases"].append((reader, c, owner))
                source = getattr(reader, "session", reader)
                if hasattr(source, "listen") and hasattr(executor, "dispatch"):

                    def tick(value):
                        if ctx.get("closed"):
                            return
                        if (c["con_id"], c["exchange"]) in getattr(source, "bidask", {}):
                            value = source.target_snapshot(c) or {}
                        if time.time() < ctx["cut_ts"]:
                            ctx["boundary_tick"] = dict(value, _continuous=True)
                        if value.get("bid_pending") or value.get("ask_pending"):
                            return
                        ctx["tick"] = value.copy()
                        if ctx.get("notified"):
                            return
                        ctx["notified"] = True
                        loop.call_soon_threadsafe(executor.market_wake, ctx)

                    source.listen(
                        c,
                        owner,
                        tick,
                        group["intent"].get("execution_options", {}).get("bid_ask_streams", 0)
                        if job["role"] == "MAIN"
                        and executor.sessions.classify(executor.journal.clock(), c)
                        not in {"RTH", "CLOSED"}
                        else 0,
                    )
        finally:
            rules = cached[1] if hot else await rules_task
        phases["prices"] = time.monotonic()
        if (isinstance(broker, IbkrSession) and broker.resident_account
                and hasattr(executor, "dispatch") and not ctx.get("closed")):
            def changed():
                if not ctx.get("closed") and ctx.get("auth") and not loop.is_closed():
                    loop.call_soon_threadsafe(executor.dispatch, job)

            watchers = broker.position_wakes.setdefault(c["con_id"], {})
            watchers[job["id"]] = changed
            ctx["position_watch"] = watchers
        ctx.update(reader=reader, contract=c, rules=rules)
        if ctx["observed"] and executor.journal.clock().timestamp() < ctx["cut_ts"]:
            q, _, target = target_quote(executor, ctx, profile, executor.journal.clock())
            ctx["before"] = dict(target=target, quote=q)
        return c

    async def account():
        snap = await executor.entry_snapshot(broker, job)
        phases["account"] = time.monotonic()
        phases["stream"] = snap.get("source") == "STREAM"
        cycle_id = executor.cycle_id(profile)
        with executor.repository.transaction(write=False) as db:
            row = db.execute(
                "SELECT payload FROM te_account_cycles WHERE account=? AND environment=? "
                "AND cycle_id=? AND status='ACTIVE'",
                (job["account"], profile.environment, cycle_id),
            ).fetchone()
        cycle = (
            json.loads(row[0])
            if row
            else await executor.cycle_for_entry(
                job["account"],
                profile.environment,
                cycle_id,
                snap,
                profile.strategy.min_entry_notional_ratio,
                profile_revision=group["profile_revision"],
            )
        )
        if not cycle:
            raise PositionReconcilePending("WAIT_CYCLE_EQUITY")
        ctx.update(cycle=cycle, snapshot=snap)
        phases["cycle"] = time.monotonic()

    async def hedge():
        if job["role"] != "MAIN" or len(group["legs"]) < 2:
            return
        leg = group["legs"][1]
        try:
            c = await read_io(reader.contract, leg["traded_ticker"], venue)
            if ctx.get("closed"):
                return
            if hasattr(reader, "subscribe_quote"):
                await read_io(reader.subscribe_quote, c, owner)
                if executor.targets.get(job["id"]) is not ctx:
                    reader.release_quote(c, owner)
                    return
                ctx["leases"].append((reader, c, owner))
                ctx["hedge"] = c
            else:
                q = await read_io(reader.quote, c, leg["side"])
                ctx["hedge_price"] = q["ask" if leg["side"] == "BUY" else "bid"]
        except (ValueError, RuntimeError, TimeoutError, MarketDataUnavailable, ConnectionError):
            pass

    # The hedge is a best-effort warmup. Its missing quote already has a
    # nominal HOLD fallback. Never delay the primary on ETF qualification.
    if hasattr(executor, "dispatch"):
        if job["role"] == "MAIN" and len(group["legs"]) > 1 and not ctx.get("warmup"):
            ctx["warmup"] = asyncio.create_task(hedge())
            ctx["warmup"].add_done_callback(lambda t: None if t.cancelled() else t.exception())
        results = await asyncio.gather(prices(), account(), return_exceptions=True)
    else:
        results = await asyncio.gather(prices(), account(), hedge(), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    generation = getattr(broker, "connection_generation", 0)
    if ctx["snapshot"].get("connection_generation", generation) != generation:
        raise SnapshotChanged("INPUT_GENERATION_LOST")
    ctx.update(
        generation=generation,
        reader_gen=getattr(reader, "connection_generation", 0),
        venue=venue,
    )
    return True


def target_quote(executor: Executor, ctx, profile, now, limit=None):
    from .target_entry import price_target

    job = ctx["job"]
    reader, c = ctx["reader"], ctx["contract"]
    source = getattr(reader, "session", reader)
    snapshot = getattr(source, "target_snapshot", None) or getattr(reader, "quote_snapshot", None)
    quote = snapshot(c) if snapshot else reader.quote(c, job["side"])
    q = executor.external_book(c["con_id"], quote)
    session = executor.sessions.classify(now, c)
    main = job["role"] == "MAIN"
    if after := ctx.get("observe_after"):
        field = "bid" if job["side"] == "BUY" else "ask"
        if q.get(field + "_received_at", 0) <= after:
            return q, session, None
    target = price_target(
        q,
        job["side"],
        session if main or session == "CLOSED" else "RTH",
        ctx["rules"],
        profile.strategy.quote_max_age_seconds,
        time.time(),
        limit,
    )
    if target and not ctx["timing"].get("resident"):
        ctx["timing"].setdefault("first_target", time.monotonic())
    return q, session, target


async def preview(executor: Executor, broker, ctx, target, session, quantity, fills, basis=None):
    from .risk_budget import merge_preview

    job = ctx["job"]
    account = job["account"]
    c = ctx["contract"]
    price = target["limit_price"]
    kwargs = dict(side=job["side"], price=price, quantity=quantity, session=session)
    phases = ctx["timing"]
    phases["preview"] = time.monotonic()
    phases["count"] = phases.get("count", 0) + 1
    allocate = executor.repository.allocate_order_id
    client = broker.profile.client_id
    op = ("preview.allocate", session, quantity, basis)
    number = None
    # Once allocation alone has failed twice, let the existing bounded SQLite
    # wait wake this operation. Never hold the issue lane during that wait.
    retry = ctx.get("allocation_retry")
    reserve = retry and retry[0] == op and retry[1] >= 2
    try:
        if reserve:
            number = await asyncio.to_thread(allocate, account, client, broker.next_id)
        async with executor.issue.setdefault(id(broker), asyncio.Lock()):
            phases["issue_lock"] = time.monotonic()
            minimum = max(broker.next_id, getattr(broker, "last_issued", -1) + 1)
            if number is None or number < minimum:
                number = None  # An overtaken reservation cannot count as a successful allocation.
                number = allocate(account, client, minimum)
            ctx.pop("allocation_retry", None)
            if reserve and (ctx.get("closed") or ctx["generation"] != getattr(broker, "connection_generation", 0)):
                raise SnapshotChanged("PREVIEW_GENERATION_LOST")
            phases["allocated"] = time.monotonic()
            phases["allocated_count"] = phases.get("allocated_count", 0) + 1
            if hasattr(broker, "start_preview"):
                request = await read_io(broker.start_preview, c, number, full=True, **kwargs)
            else:
                request = None
    except Exception as exc:
        if getattr(exc, "preview_api_entered", False):
            phases["issued"] = phases.get("issued", 0) + 1
        if number is None and storage_busy(exc):
            phases["id_busy"] = phases.get("id_busy", 0) + 1
            ctx["allocation_retry"] = (op, retry[1] + 1 if retry and retry[0] == op else 1)
            exc.execution_op = op
            exc.waited_for_writer = bool(reserve)
        raise
    phases["issued"] = phases.get("issued", 0) + 1
    response = (
        await read_io(broker.await_preview, request)
        if request
        else await read_io(broker.what_if, c, number, **kwargs)
    )
    phases["resumed"] = time.monotonic()
    if isinstance(request, dict):
        if "issue_time" in request and "ready_time" in request:
            phases.setdefault("first_issue", request["issue_time"])
            phases["wait_us"] = phases.get("wait_us", 0) + round(
                (request["ready_time"] - request["issue_time"]) * 1e6)
            phases["callbacks"] = len(request["rows"])
        for tag in ("thread_time", "issue_time", "issue_return", "callback_time", "ready_time",
                    "initial_time", "complete_time"):
            if tag in request:
                phases[tag] = request[tag]
    if response.get("status") != "VALIDATED" or not (numbers := merge_preview(response["rows"])):
        raise ValueError("MARGIN_CHECK_UNAVAILABLE")
    phases["validated"] = phases.get("validated", 0) + 1
    # Only a completed numeric probe is evidence for the no-progress test.
    ctx["probe"] = basis
    ctx.pop("pending_preview", None)
    return dict(
        numbers,
        preview_id=number,
        account=account,
        generation=ctx["generation"],
        session=session,
        prices=target.get("prices"),
        con_id=c["con_id"],
        side=job["side"],
        p0=price,
        n0=quantity,
        mark=target["mark"],
        sides=target["sides"],
        covered=[f["exec_id"] for f in fills],
        account_basis=ctx["snapshot"]["at"],
        position_basis=ctx["position_basis"],
    )


async def cancel_target(executor: Executor, ctx, a, broker, reason, *, urgent=False):
    if a.get("terminal_evidence") or a.get("cancel_intent"):
        return
    if not getattr(broker, "healthy", True):
        executor.recovery.check(a["account"])  # retry on the original writer only
        if not ctx.get("task"):
            await executor.launch(ctx, "reconnected", read_io(broker.connect))
        elif ctx["task"].done():
            ctx.pop("task").result()
            ctx.pop("kind", None)
        executor.schedule(ctx, 0.05)
        return
    if (
        a["account"] != broker.profile.expected_account_id
        or a["client_id"] != broker.profile.client_id
    ):
        raise ValueError("ORDER_OWNER_MISMATCH")
    repo = executor.repository
    stamp = executor.journal.clock().isoformat()
    if urgent and not ctx.get("cancel"):
        ctx["cancel"] = dict(
            at=stamp, reason=reason, generation=getattr(broker, "connection_generation", 0)
        )
        try:
            broker.cancel(a)
        except Exception:
            ctx["cancel"]["unknown"] = True
            raise
        if hasattr(executor, "dispatch"):
            # A prompt terminal can absorb the audit write. Otherwise the
            # next turn persists it even if the original stop has cleared.
            executor.schedule(ctx, 0.010)
            return
    intent = ctx.get("cancel") or dict(at=stamp, reason=reason)
    repo.update_attempt(a, cancel_intent=intent, state="CANCEL_PENDING", cancel_sent_at=stamp)
    if not ctx.get("cancel"):
        ctx["cancel"] = intent
        broker.cancel(a)
    executor.schedule(ctx, 1.5)


async def refresh_snapshot(executor, ctx, broker, job, reason, proof=True):
    async def refresh():
        if reason == "stream_probe":
            result = await executor.entry_snapshot(broker, job)
        else:
            result = await executor._sync(broker, job["account"], force=True)
        if result.get("connection_generation", ctx["generation"]) != ctx["generation"]:
            raise SnapshotChanged("REFRESH_GENERATION_LOST")
        if result.get("complete"):
            ctx[reason] = proof
            ctx["timing"][reason] = True
            if reason == "residual_sync":
                ctx["authority_checked"] = False
        return result

    return await executor.launch(ctx, "snapshot", refresh())


async def verify_target(executor: Executor, broker, account, kind):
    if not getattr(broker, "healthy", True):
        await read_io(broker.connect)
    if kind == "RECOVER" or not hasattr(broker, "check_orders"):
        return await executor._sync(broker, account, force=True)
    key = (id(broker), kind)
    lock = executor.check_locks.setdefault(key, asyncio.Lock())
    started = time.monotonic()
    async with lock:
        generation = getattr(broker, "connection_generation", 0)
        if getattr(lock, "verified_at", 0) > started and lock.generation == generation:
            return dict(kind=kind, connection_generation=generation)
        await read_io(broker.check_orders, kind)
        await executor.wait_watermark(executor.repository.event_heads.get(account, 0))
        if generation != getattr(broker, "connection_generation", 0):
            raise SnapshotChanged("CHECK_GENERATION_LOST")
        lock.generation = generation
        lock.verified_at = time.monotonic()
        return dict(kind=kind, connection_generation=generation)


def settle_in(db, executor, ctx, a, job, stop, now, cursor, fills):
    repo = executor.repository
    if repo.spill.pending or cursor < repo.event_heads.get(job["account"], 0):
        return False
    current = repo.require("jobs", job["id"], db=db)
    if current["entry"].get("active_attempt_id") != a["id"]:
        return False
    if db.execute(
        "SELECT 1 FROM runtime_values WHERE namespace='execution_event_gaps' "
        "AND json_extract(payload,'$.account')=? AND "
        "(json_extract(payload,'$.con_id') IS NULL OR "
        "json_extract(payload,'$.con_id')=?) LIMIT 1",
        (job["account"], a["contract"]["con_id"]),
    ).fetchone():
        return False
    if ctx.get("cancel") and not a.get("cancel_intent"):
        a.update(cancel_intent=ctx["cancel"], cancel_sent_at=ctx["cancel"]["at"])
    a.update(state="SETTLED", settled_at=now.isoformat())
    db.execute("UPDATE te_attempts SET state='SETTLED',payload=? WHERE id=?", (encode(a), a["id"]))
    entry = current["entry"]
    entry.pop("active_attempt_id", None)
    entry["settled_at"] = a["settled_at"]
    if (a.get("cancel_intent") or {}).get("reason") == "OBSERVE":
        entry["observe_after"] = (a.get("terminal_evidence") or {}).get(
            "received_at"
        ) or time.time()
    if entry.get("resize_to") is not None:
        entry["q_cap"] = min(entry["q_cap"], entry.pop("resize_to"))
    current.update(state="READY", due_at=now.isoformat())
    done = entry.get("effective_qty", 0) >= entry["q_cap"]
    if done or stop or current.get("exit_requested_at"):
        repo.finish(
            current,
            stop or ("ORDER_FILLED" if done else "POSITION_EXIT_REQUESTED"),
            complete=done and entry["q_cap"] == entry["Q"],
            db=db,
            settlement_fills=fills,
        )
    else:
        groups.save_job(db, current)
        repo.touch(db, job["account"])
    return True


def close_at_watermark(db, executor, ctx, attempt_id, through):
    """Fuse proven stop cancellations with the cursor commit. No outbound work."""
    from .order_control import reconcile_need

    reason = (ctx.get("cancel") or {}).get("reason")
    if reason not in {"POSITION_EXIT_REQUESTED", "ENTRY_WINDOW_ENDED"} or ctx.get("task"):
        return None
    repo, broker, job = executor.repository, ctx["broker"], ctx["job"]
    account = job["account"]
    if (
        account in executor.callback_faults
        or not getattr(broker, "healthy", True)
        or through < max(executor.legacy_fee_watermark, repo.event_heads.get(account, 0))
    ):
        return None
    # Read the final projection after every row in this slice, including
    # quantity conflicts and execution corrections later in the same batch.
    a = repo.require("attempts", attempt_id, db=db)
    if a["state"] in {"SETTLED", "NOT_SENT"}:
        return None
    group = repo.require("executions", job["execution_id"], db=db)
    route = a["contract"]["exchange"] + "/" + a["session"]
    if route not in group["intent"].get("execution_options", {}).get("fast_settle", []):
        return None
    gen = getattr(broker, "connection_generation", 0)
    if gen != (a.get("terminal_evidence") or {}).get("generation"):
        return None
    fills = repo.fills(job["id"], db=db)
    effective = sum(int(decimal(f["quantity"])) for f in fills if f["attempt_id"] == attempt_id)
    if reconcile_need(a, effective, gen) != "SETTLE":
        return None
    if settle_in(db, executor, ctx, a, job, reason, executor.journal.clock(), through, fills):
        return a
    return None


async def reconcile_target(executor: Executor, ctx, a, job, group, broker, fills, stop, now):
    from .order_control import reconcile_need

    repo = executor.repository
    gen = getattr(broker, "connection_generation", 0)
    n = sum(int(decimal(f["quantity"])) for f in fills if f["attempt_id"] == a["id"])
    need = reconcile_need(a, n, gen)
    route = a["contract"]["exchange"] + "/" + a["session"]
    opts = group["intent"].get("execution_options", {})
    key = (a["id"], a.get("last_broker_error_id"), n, a.get("broker_status"),
           a.get("action_seq", len(a["changes"])), gen, a.get("revision_row"))
    checked = ctx.get("checked")
    if checked and (checked.get("connection_generation", gen) != gen or ctx.get("checking") != key):
        checked = None
    if checked and isinstance(checked, dict) and checked.get("complete") and need == "RECOVER":
        if a.get("revision_row") or a.get("corrected_terminal") or a.get("quantity_conflict"):
            from .ownership import revision_proof, record_revision
            with repo.transaction(write=False) as db:
                proven = revision_proof(repo, db, a, fills, checked)
            if proven:
                record_revision(repo, a)
                need = reconcile_need(a, n, gen)
        if (
            need == "RECOVER" and a.get("terminal_evidence")
            and a["terminal_evidence"].get("filled") is not None
            and not a.get("quantity_conflict")
        ):
            a = repo.update_attempt(a, reconciled_generation=gen)
            need = reconcile_need(a, n, gen)
    ctx.pop("checked", None)
    if checked and (need != "SETTLE" or checked.get("kind") != "OPEN"):
        ctx["verified"] = key
    if (
        need == "SETTLE"
        and (not getattr(broker, "healthy", True) or route not in opts.get("fast_settle", []))
        and ctx.get("verified") != key
    ):
        need = "EXECUTIONS"
    if need == "SETTLE" and (
        not getattr(broker, "healthy", True)
        or gen != a["terminal_evidence"].get("generation")
        and not a.get("reconciled_generation")
    ):
        need = "RECOVER"
    if need == "SETTLE":
        with repo.transaction() as db:
            if not settle_in(db, executor, ctx, a, job, stop, now, executor.cursor, fills):
                return True
        executor.remember_order(a)
        if (a.get("cancel_intent") or {}).get("reason") == "OBSERVE":
            ctx["observation_start"] = datetime.fromisoformat(a["cancel_intent"]["at"])
        # A closed, quantity-matched attempt has no unknown remainder.
        # Reuse the attribution proof for the same job and contract only.
        for k in ("cancel", "verified", "checked", "probe", "masked_since", "recheck", "basis_pending"):
            ctx.pop(k, None)
        executor.schedule(ctx, 0)
        return True
    if (
        need != "RECOVER"
        and not a.get("terminal_evidence")
        and not a.get("cancel_intent")
        and not a.get("pending")
        and not a.get("held")
        and n < a["quantity"]
        and decimal(a.get("broker_filled", 0)) <= n
    ):
        return False
    if (
        a.get("restricted")
        and n < a["quantity"]
        and a.get("broker_status") in {"Submitted", "PreSubmitted"}
        and not (a.get("terminal_evidence") or a.get("cancel_intent") or a.get("quantity_conflict"))
        and not (a.get("pending") or {}).get("error")
        and decimal(a.get("broker_filled", 0)) <= n
        and getattr(broker, "healthy", True)
        and (a.get("restriction_clock") or [gen])[0] == gen
    ):
        # A working, price-capped or locate-held order can still trade.
        # Only skip repricing. Hedge orders still have their own wait deadline.
        return job["role"] == "MAIN"
    request = a.get("cancel_intent") or a.get("pending") or {}
    elapsed = (
        now
        - datetime.fromisoformat(request.get("at") or request.get("requested_at") or a["sent_at"])
    ).total_seconds()
    if not a.get("terminal_evidence") and elapsed < 1.5 and not request.get("error"):
        executor.schedule(ctx, 1.5 - elapsed)
        return True
    if ctx.get("task"):
        return True
    if (
        ctx.get("verified") == key
        and getattr(broker, "healthy", True)
        and now.timestamp() < ctx.get("recheck", 0)
    ):
        if (
            a.get("cancel_intent")
            and a.get("working_after_cancel")
            and not a.get("terminal_evidence")
        ):
            repo.update_attempt(
                a, cancel_intent=None, cancel_rejected=False, working_after_cancel=False
            )
            ctx.pop("cancel", None)
            ctx.pop("verified", None)
            executor.schedule(ctx, 0)
        elif (
            not a.get("cancel_intent")
            and not a.get("terminal_evidence")
            and (a.get("pending") or a.get("held"))
        ):
            await cancel_target(executor, ctx, a, broker, "UNCONFIRMED", urgent=True)
            ctx.pop("verified", None)
        elif job["state"] != "RECONCILE_REQUIRED":
            error = ("FILL_REVISION_REVIEW_REQUIRED" if a.get("revision_row")
                     else "ORDER_EVIDENCE_GAP")
            repo.update_job(job, state="RECONCILE_REQUIRED", error=error, delay=5)
        return True
    ctx["checking"] = key
    if need == "HOLD":
        need = "EXECUTIONS" if decimal(a.get("broker_filled", 0)) > n else "RECOVER"
    ctx["recheck"] = now.timestamp() + 30
    await executor.launch(ctx, "checked", verify_target(executor, broker, job["account"], need))
    return True


def session_changed(ctx, executor, broker, now):
    return ctx.get("inputs") and (
        ctx["venue"] != executor.sessions.venue(now)
        or ctx["generation"] != getattr(broker, "connection_generation", 0)
        or ctx["reader_gen"] != getattr(ctx["reader"], "connection_generation", 0)
    )


def position_guard(executor, ctx, active, stream, fills, outstanding, now):
    """Only an unconfirmed delta inside this one order may briefly lead executions."""
    auth = ctx["auth"]
    contract = ctx["contract"]["con_id"]
    if ctx.get("external_execution"):
        return "INVALID"
    pending = ctx.get("basis_pending")
    if not stream:
        return "INVALID" if pending and now >= pending[1] else None
    seen = decimal(stream["positions"].get(contract, 0))
    delta = (seen - decimal(auth["position_basis"])) * (1 if ctx["job"]["side"] == "BUY" else -1)
    used = sum(int(decimal(f["quantity"])) for f in fills if f["exec_id"] not in auth["covered"])
    if (not delta.is_finite() or delta < 0 or delta != delta.to_integral_value()
            or delta > min(auth["n0"], used + outstanding)):
        return "INVALID"
    if delta <= used:
        ctx.pop("basis_pending", None)
        return None
    if (not active or auth["generation"] != stream.get("connection_generation")
            or pending and (pending[0] != active["id"] or now >= pending[1])):
        return "INVALID"
    if not pending:
        from datetime import timedelta

        pending = ctx["basis_pending"] = (active["id"], now + timedelta(milliseconds=300))
        note(ctx, "position_lead", delta=str(delta), attributed=used, remaining=outstanding)
    executor.schedule(ctx, (pending[1] - now).total_seconds())
    return "KEEP"


def finish_unsent(executor, ctx):
    attempted, job, group, proposed = ctx["unsent"]
    current = executor.repository.unsent(attempted, job, group, proposed)
    ctx.pop("unsent")
    # This particular version never reached the wire. Do not retire its price.
    executor.own.pop(attempted["id"], None)
    if current["state"] not in ("NOT_SENT", "SETTLED"):
        executor.remember_order(current)
    timing = ctx["timing"]
    timing["unsent"] = timing.get("unsent", 0) + 1
    executor.schedule(ctx, 0)
    if error := ctx.pop("fence_error", None):
        raise error


async def advance_v2(executor: Executor, job, *, issuing=False):
    from doxagent.exit_strategy.repository import entry_blocked

    from . import risk_budget as risk
    from . import target_entry as te
    from .configuration import active_in
    from .independent_budget import fee_reserve
    from .opposite_exit import entry_lock
    from .order_control import choose_action, versions
    from .repository import ActionChanged

    repo = executor.repository
    now = executor.journal.clock()
    identity = job["id"]
    account = job["account"]
    role = job["role"]
    main = role == "MAIN"
    entry = job.get("entry", {}).copy()
    active_id = entry.get("active_attempt_id")
    with repo.transaction(write=False) as db:
        group = repo.require("executions", job["execution_id"], db=db)
        active = repo.get("attempts", active_id, db=db) if active_id else None
    cut, end = te.window(group["intent"])
    cutoff = (group.get("signal_cycle") or {}).get("exit_at") if main else None
    if cutoff:
        cutoff = datetime.fromisoformat(cutoff)
        end = min(end, cutoff)
    if not main:
        end = datetime.fromisoformat(group["intent"]["expires_at"])
    if job.get("entry_session_end"):
        end = min(end, datetime.fromisoformat(job["entry_session_end"]))
    ctx = executor.targets.get(identity)
    if ctx is None:
        profile = repo.profile(group["profile_revision"])
        broker = executor.broker(group["profile_revision"])
        ctx = executor.targets[identity] = dict(
            job=job, leases=[], observed=now < cut, profile=profile, broker=broker,
            timing={"start": time.monotonic(), "age_ms": round((now - datetime.fromisoformat(
                (group["intent"].get("released_at") if main else group.get("main_finished_at")) or group["created_at"]
            )).total_seconds()*1000, 2)}
        )
        if stamps := getattr(executor, "scan_times", None):
            ctx["timing"].update(scan=stamps[0], jobs=stamps[1])
    else:
        profile, broker = ctx["profile"], ctx["broker"]
    ctx["cut_ts"] = cut.timestamp()
    cleanup = ctx.get("unsent")
    if cleanup:
        attempted, prior = cleanup[:2]
        if (attempted["pending"]["kind"] == "NEW" or not active
                or active["id"] != attempted["id"] or ctx.get("cancel")
                or (active.get("pending") or {}).get("seq") != attempted["pending"]["seq"]):
            return finish_unsent(executor, ctx)
        # Only the last confirmed order can trade. Keep live fills/anchors and
        # run the existing withdrawal checks before retrying any ordinary write.
        active = dict(active, pending=None)
        executor.own.pop(active_id, None)
        for field in ("q_cap", "auth"):
            if field in prior.get("entry", {}):
                entry[field] = prior["entry"][field]
    if main and not ctx["observed"] and not entry and not job.get("cycle_id"):
        # No action was ever committed. A late first dispatch has no pre-cut
        # price to recover. Lock its first usable price, keeping the original end.
        ctx["observed"] = True
    ctx["observe_after"] = entry.get("observe_after")
    side = job["side"]
    if active_id and not active:
        raise PositionReconcilePending("MISSING_ACTIVE_ATTEMPT")
    stop = job.get("entry_abandon_reason") or entry.get("stopped_reason")
    if job.get("exit_requested_at") or group.get("exit_requested_at"):
        stop = "POSITION_EXIT_REQUESTED"
    elif max(job.get("failures", 0), job.get("entry_failures", 0)) >= ENTRY_FAILURE_LIMIT:
        stop = ENTRY_ABANDONED
    elif cutoff and now >= cutoff:
        stop = "CYCLE_CLOSED"
    elif now >= end:
        stop = "ENTRY_WINDOW_ENDED" if main else "EXPIRED_SEMANTIC_DAY"
    elif not (
        profile.long_enabled
        if group["intent"]["trade"]["decision"] == "LONG"
        else profile.short_enabled
    ):
        stop = "DIRECTION_DISABLED"
    elif job.get("cycle_id") and job["cycle_id"] != executor.cycle_id(profile):
        stop = "CYCLE_CLOSED"
    elif not main and active and active.get("main_notional_usd") != job.get("main_notional_usd"):
        await cancel_target(executor, ctx, active, broker, "HEDGE_RESIZE", urgent=True)
    if (
        active
        and active.get("restricted")
        and not stop
        and session_changed(ctx, executor, broker, now)
    ):
        stop = "SESSION_CHANGED"
    withdrawable = (
        active and not active.get("cancel_intent") and not active.get("terminal_evidence")
    )
    fills = None
    tentative = False
    if not stop:
        executor.schedule(ctx, ((min(cut, end) if main and now < cut else end) - now).total_seconds())
        with repo.transaction(write=False) as db:
            cfg = active_in(db, job["ticker"])
            stop = groups.entry_block_reason(group, job, now, cfg["configuration"] if cfg else None)
            if entry_lock(db, group) or entry_blocked(db, account, job["ticker"]):
                stop = "POSITION_EXIT_REQUESTED"
            elif active and not stop and not ctx.get("cancel") and entry.get("Q"):
                # Reuse this read snapshot, even under a blocked writer.
                if repo.pending_fills and withdrawable:
                    fills, tentative = repo.withdrawal_fills(db, job, active)
                else:
                    fills = repo.fills(identity, db=db)
    ctx["waiting_echo"] = bool(active and (active.get("pending") or active.get("restricted")))
    if active:
        executor.remember_order(active)
        if withdrawable and (stop or ctx.get("cancel")):
            if (
                hasattr(executor, "dispatch")
                and ctx.get("cancel")
                and executor.cursor < repo.event_heads.get(account, 0)
            ):
                executor.waiting_events[identity] = repo.event_heads[account]
                return
            await cancel_target(executor, ctx, active, broker, stop, urgent=True)
            return
    if stop and not active:
        repo.finish(job, stop, disabled=stop == "DIRECTION_DISABLED")
        return
    if (
        withdrawable
        and active.get("pending")
        and active["pending"].get("kind") == "NEW"
        and active["pending"].get("error")
    ):
        await cancel_target(executor, ctx, active, broker, "REQUEST_REJECTED", urgent=True)
        return

    # The event barrier fences new exposure and settlement, never a necessary
    # withdrawal. Keep the original watermark wake and the normal fast path.
    watermark = max(executor.legacy_fee_watermark, repo.event_heads.get(account, 0))
    lag = executor.cursor < watermark
    blocked = account in executor.callback_faults or repo.spill.pending
    worker = hasattr(executor, "dispatch")
    if lag and worker:
        executor.waiting_events[identity] = watermark
    if (
        not active
        and worker
        and repo.appending
        and any(a == account for a, _ in tuple(repo.appending))
    ):
        executor.waiting_events[identity] = max(executor.cursor + 1, watermark)
        return
    protect_only = blocked or lag or tentative
    if protect_only and not cleanup and not (withdrawable and (
        (main and now >= cut) or fills or ctx.get("basis_pending") or ctx.get("external_execution")
        or (ctx.get("auth") and getattr(broker, "resident_account", False))
    )):
        if lag and not worker and not blocked:
            executor.drain_events()
            return await advance_v2(executor, repo.require("jobs", identity))
        return
    if fills is None:
        fills = repo.fills(identity) if entry.get("Q") else []
    filled = sum(int(decimal(f["quantity"])) for f in fills)
    outstanding = 0
    if active:
        outstanding = active["quantity"] - sum(
            int(decimal(f["quantity"])) for f in fills if f["attempt_id"] == active["id"]
        )
        if filled + outstanding > entry["q_cap"]:
            stop = "LATE_FILL_OVER_TARGET"
            if not active.get("cancel_intent") and not active.get("terminal_evidence"):
                await cancel_target(executor, ctx, active, broker, stop, urgent=True)
                return
    complete = filled and filled == entry.get("q_cap") and not outstanding
    if main and now >= cut and not stop and not complete:
        anchor = entry.get("anchor")
        frozen = ctx.get("frozen")
        if ctx.get("rules") and ctx.get("observed") and not frozen:
            frozen = ctx["frozen"] = ctx.get("before") or {}
            prior = ctx.get("boundary_tick") or frozen.get("quote")
            if prior:
                q = executor.external_book(ctx["contract"]["con_id"], prior)
                session = executor.sessions.classify(cut, ctx["contract"])
                stamp = time.time() - (now - cut).total_seconds()
                own_side = "bid" if side == "BUY" else "ask"
                if (
                    ctx.get("observe_after")
                    and q.get(own_side + "_received_at", 0) <= ctx["observe_after"]
                ):
                    frozen["target"] = None
                else:
                    frozen["target"] = te.price_target(
                        q,
                        side,
                        session,
                        ctx["rules"],
                        profile.strategy.quote_max_age_seconds,
                        stamp,
                    )
                if (
                    not frozen.get("target")
                    and active
                    and not filled
                    and q.get("masked") == own_side
                    and active.get("confirmed")
                    and not active.get("pending")
                    and not active.get("held")
                    and not active.get("cancel_intent")
                    and (proof := ctx.get("clean_passive"))
                ):
                    old, venue, captured = proof
                    # Reuse only a recent external candidate that actually
                    # produced this confirmed passive order. Never price off self.
                    top = "ask" if side == "BUY" else "bid"
                    if (
                        venue == session
                        and 0 <= stamp - captured <= profile.strategy.quote_max_age_seconds
                        and valid_quote_side(
                            q, side, profile.strategy.quote_max_age_seconds, now=stamp
                        )
                        and decimal(q[top]) == decimal(old["prices"][int(side == "BUY")])
                        and decimal(active["confirmed"]["price"]) == decimal(old["limit_price"])
                    ):
                        frozen["target"] = old
        if not ctx["observed"] and (not anchor or anchor.get("status") != "FIXED"):
            stop = "PROTECTION_EVIDENCE_LOST"
        elif ctx.get("rules") or (active and active.get("rules")):
            rules = ctx.get("rules") or active["rules"]
            candidate = (frozen or {}).get("target")
            if anchor and anchor.get("status") == "NO_PRICE_AT_CUT" and ctx["observed"]:
                if not ctx.get("after") and ctx.get("reader"):
                    ctx["after"] = target_quote(executor, ctx, profile, now)[2]
                candidate = ctx.get("after")
            if ctx.get("frozen_anchor"):
                entry["anchor"] = ctx["frozen_anchor"]
            revised = te.boundary(
                cut, now, entry, fills, side, rules, candidate, observed=ctx["observed"]
            )
            if (
                revised
                and revised["status"] == "NO_PRICE_AT_CUT"
                and not anchor
                and not active
                and ctx.get("reader")
                and now > cut
            ):
                # A late timer can already see the first external quote after the
                # cutoff. Keep it as post-cut evidence without waiting for another tick.
                after = target_quote(executor, ctx, profile, now)[2]
                if after:
                    ctx["after"] = after
                    revised = te.boundary(cut, now, entry, fills, side, rules, after, observed=True)
            if revised:
                ctx["frozen_anchor"] = revised
            if not revised:
                stop = "PROTECTION_EVIDENCE_LOST"
            else:
                entry["anchor"] = revised
                cap = revised.get("limit")
                if (
                    withdrawable
                    and (
                        not cap
                        or any(
                            p > decimal(cap) if side == "BUY" else p < decimal(cap)
                            for p in versions(active)
                        )
                    )
                ):
                    await cancel_target(
                        executor, ctx, active, broker, "PRICE_PROTECTION", urgent=True
                    )
                    return
                if revised != anchor and not protect_only and not cleanup:
                    job = repo.update_job(job, entry=entry)
                    entry = entry.copy()
                if not cap and not active and ctx.get("inputs"):
                    return
        if stop and withdrawable:
            await cancel_target(executor, ctx, active, broker, stop, urgent=True)
            return
    # Stop, quantity and price protection always win. Do not wait behind an echo,
    # a quote refresh or a stalled cursor once a previously detected lead expires.
    keep_basis = False
    stream = None
    if (withdrawable and not ctx.get("cancel") and ctx.get("auth") and ctx.get("contract")
            and getattr(broker, "resident_account", False)
            and group["account_type"] == "MARGIN"):
        stream = broker.resident_snapshot()
        decision = position_guard(executor, ctx, active, stream, fills, outstanding, now)
        if decision == "INVALID":
            ctx.update(authority_checked=False, auth=None)
            await cancel_target(executor, ctx, active, broker, "POSITION_BASIS_CHANGED", urgent=True)
            return
        keep_basis = decision == "KEEP"
    if cleanup:
        return finish_unsent(executor, ctx)
    if protect_only:
        if lag and not worker and not blocked:
            executor.drain_events()
            return await advance_v2(executor, repo.require("jobs", identity))
        return
    cost = sum((decimal(f["quantity"]) * decimal(f["price"]) for f in fills), Decimal(0))
    if task := ctx.get("task"):
        if task.done():
            ctx.pop("task")
            kind = ctx.pop("kind")
            try:
                ctx[kind] = task.result()
            except Exception as exc:
                if kind == "auth" and margin_denial(exc):
                    return await probe_minimum(executor, ctx, job, group, broker, fills)
                raise
    if active:
        if await reconcile_target(executor, ctx, active, job, group, broker, fills, stop, now):
            return
        if active.get("confirmed") and (started := ctx.pop("observation_start", None)):
            # Raise the interval for a slow book only within this build window.
            ctx["measured_gap"] = max(ctx.get("measured_gap", 0), (now - started).total_seconds())
        if (
            role == "HEDGE"
            and (now - datetime.fromisoformat(active["sent_at"])).total_seconds()
            >= profile.strategy.order_wait_seconds
        ):
            await cancel_target(executor, ctx, active, broker, "HEDGE_WAIT")
            return
        if not main:
            if active.get("cancel_intent"):
                return
            executor.schedule(
                ctx,
                max(
                    0,
                    profile.strategy.order_wait_seconds
                    - (now - datetime.fromisoformat(active["sent_at"])).total_seconds(),
                ),
            )
            return
    if stop:
        if not active:
            repo.finish(job, stop)
        return
    if ctx.get("task"):
        return
    if not active:
        executor.recovery.check(account)
    if session_changed(ctx, executor, broker, now):
        if active:
            await cancel_target(executor, ctx, active, broker, "SESSION_CHANGED", urgent=True)
        else:
            executor.release_target(identity)
        return
    if not ctx.get("inputs"):
        if ctx["leases"]:
            for reader, contract, owner in ctx["leases"]:
                reader.release_quote(contract, owner)
            ctx["leases"].clear()
        if not await executor.launch(ctx, "inputs", inputs(executor, ctx, group, profile, broker)):
            return
        # In single-step operation the caller awaited remote IO inline.
        return await advance_v2(executor, repo.require("jobs", identity))
    if not getattr(broker, "healthy", True):
        raise ConnectionError("BROKER_UNAVAILABLE")
    if ctx["cycle"]["cycle_id"] != executor.cycle_id(profile):
        if not active:
            repo.finish(job, "CYCLE_CLOSED")
        return
    c = ctx["contract"]
    if active and c["con_id"] != active["contract"]["con_id"]:
        await cancel_target(executor, ctx, active, broker, "CONTRACT_CHANGED", urgent=True)
        return
    if not active:
        ctx["timing"]["quote"] = time.monotonic()
    quote, session, target = target_quote(
        executor, ctx, profile, now, (entry.get("anchor") or {}).get("limit")
    )
    if not active and target and (edge := entry.get("rejected_edge")):
        limit = decimal(target["limit_price"])
        if limit >= decimal(edge) if side == "BUY" else limit <= decimal(edge):
            return
    if main and now < cut:
        ctx["before"] = dict(target=target, quote=quote)
        if target and target["mode"] == "PASSIVE":
            ctx["clean_passive"] = (target, session, time.time())
        ctx["boundary_tick"] = quote
    if active and (
        session != active["session"] or (not ctx.get("auth") and group["account_type"] == "MARGIN")
    ):
        await cancel_target(executor, ctx, active, broker, "SESSION_CHANGED", urgent=True)
        return
    field = "bid" if side == "BUY" else "ask"
    observing = (
        active
        and main
        and not target
        and quote.get("masked") == field
        and active.get("confirmed")
        and not active.get("pending")
        and not active.get("held")
        and session != "RTH"
        and valid_quote_side(quote, side, profile.strategy.quote_max_age_seconds)
    )
    if not observing:
        ctx.pop("masked_since", None)
    if not target:
        if keep_basis:
            return
        after = ctx.get("observe_after")
        if (
            after
            and not active
            and hasattr(ctx["reader"], "refresh_observed")
            and quote.get(field + "_received_at", 0) <= after
            and ctx.get("refresh_observed") != after
            and time.time() - after >= 0.5
        ):
            ctx["refresh_observed"] = after
            await executor.launch(
                ctx,
                "refresh",
                read_io(ctx["reader"].refresh_observed, c, "target:" + identity, field, after),
            )
            return
        if (
            (not quote or quote.get("error"))
            and hasattr(ctx["reader"], "watch_quote")
            and time.monotonic() >= ctx.get("refresh_at", 0)
        ):
            ctx["refresh_at"] = time.monotonic() + profile.strategy.request_timeout_seconds
            await executor.launch(
                ctx,
                "refresh",
                read_io(
                    ctx["reader"].watch_quote,
                    c,
                    "target:" + job["id"],
                    side=side,
                    strategy=profile.strategy,
                ),
            )
        if observing:
            gap = (
                group["intent"]
                .get("execution_options", {})
                .get("observation_gap", {})
                .get(c["exchange"] + "/" + session)
            )
            if te.observation_due(
                (now - ctx.setdefault("masked_since", now)).total_seconds(),
                (end - now).total_seconds(),
                max(gap, ctx.get("measured_gap", 0)) if gap else None,
            ):
                await cancel_target(executor, ctx, active, broker, "OBSERVE")
        return
    cycle = ctx["cycle"]
    snapshot = ctx["snapshot"]
    cash = group["account_type"] == "CASH"
    if getattr(broker, "resident_account", False):
        stream = stream or broker.resident_snapshot()
        if not stream:
            # A concurrent account refresh temporarily clears the stream flag.
            # Recheck under the shared sync lock rather than forcing N more syncs.
            if ctx.pop("stream_probe", False):
                raise PositionReconcilePending("ACCOUNT_STREAM_UNAVAILABLE")
            await refresh_snapshot(executor, ctx, broker, job, "stream_probe")
            return
        ctx.pop("stream_probe", None)
        snapshot = {**snapshot, **stream, "source": "STREAM"}
    if not active and not cash and ctx.get("auth") and snapshot.get("source") == "STREAM":
        if position_guard(executor, ctx, None, snapshot, fills, 0, now) == "INVALID":
            ctx.update(authority_checked=False, auth=None)
            ctx.pop("external_execution", None)
    if not active:
        ctx.pop("basis_pending", None)
        if not ctx.get("auth"):
            ctx.pop("external_execution", None)
    if not active and ctx.get("authority_checked"):
        with repo.transaction(write=False) as db:
            if db.execute(
                "SELECT 1 FROM te_lot_adjustments WHERE rowid>? AND account=? AND con_id=? LIMIT 1",
                (snapshot.get("ownership_adjust_start", 0), account, c["con_id"]),
            ).fetchone():
                ctx.pop("authority_checked", None)
    if not active and not ctx.get("authority_checked", False):
        try:
            executor._position_check(job, c, snapshot)
        except PositionReconcilePending:
            if not ctx.get("refreshed"):
                await refresh_snapshot(executor, ctx, broker, job, "refreshed")
                return
            raise
        ctx["authority_checked"] = True
    u = decimal(group["main_limit_usd"])
    hard = decimal(group["hedge_hard_cap_usd"])
    ratio = decimal(group["trading_config"]["hedge_ratio"])
    hedged = len(group["legs"]) > 1
    fee = fee_reserve(u, hard, ratio, hedged)
    with repo.transaction(write=False) as db:
        auth = ctx.get("auth")
        if (
            not cash
            and not active
            and auth
            and auth["covered"]
            and auth["covered"] != (entry.get("auth") or {}).get("covered", [])
        ):
            # The residual preview prices only the remainder. Until the
            # account has absorbed earlier executions, keep their unproved
            # upper bound separate from the new working order.
            holds = group.get("commitments", {}).copy()
            prior_key = role + "_PRIOR"
            previous = holds.get(role, {})
            prior = holds.get(prior_key, {})
            holds[prior_key] = dict(
                cid=c["con_id"],
                closed=entry.get("settled_at", now.isoformat()),
                watermark=db.execute("SELECT COALESCE(MAX(rowid),0) FROM te_fills").fetchone()[0],
                **{
                    k: str(decimal(previous.get(k, 0)) + decimal(prior.get(k, 0)))
                    for k in ("funds", "maintenance")
                },
            )
            group = dict(group, commitments=holds)
        view = repo.risk_view(db, group, job, snapshot, cycle, fee)
    unit = decimal(target["sizing_price"])
    price = decimal(target["limit_price"])
    first = not entry.get("Q")
    if keep_basis:
        # Never resize an existing order based on an unconfirmed future candidate.
        # Evaluate the actual live terms, retaining all normal capacity checks.
        price = decimal(active["limit_price"])
        unit = decimal(active["sizing_price"])
    if main and first:
        floor, qty = risk.initial_plan(u, view.nominal, unit)
    elif main:
        floor = 1
        qty = risk.reprice_quantity(u, view.nominal, cost, unit, entry["q_cap"] - filled)
    else:
        floor = 1
        qty = risk.hedge_size(
            decimal(job["main_notional_usd"]), ratio, hard, unit, hard - cost, cost
        )
    if cash:
        qty = min(qty, int(max(Decimal(0), view.funds) // unit))
    qty = min(qty, entry.get("q_cap", filled + qty) - filled)
    auth = ctx.get("auth")
    if auth:
        used = sum(
            int(decimal(f["quantity"])) for f in fills if f["exec_id"] not in auth["covered"]
        )
        qty = min(qty, auth["n0"] - used)
    if qty < max(floor, 1):
        if active:
            await cancel_target(executor, ctx, active, broker, "CAPACITY", urgent=True)
        else:
            repo.finish(job, "PORTFOLIO_CAPACITY_EXHAUSTED" if main else "HEDGE_INCOMPLETE")
        return
    if not cash:
        ctx["position_basis"] = str(snapshot["positions"].get(c["con_id"], 0))
        valid = (
            auth
            and auth["preview_id"] not in getattr(broker, "invalid_previews", ())
            and auth["generation"] == ctx["generation"]
            and auth["session"] == session
            and auth["con_id"] == c["con_id"]
        )
        if (
            valid
            and auth["covered"]
            and not set(auth["covered"]).issubset(f["exec_id"] for f in fills)
        ):
            valid = False
        mark = risk.market_move(auth, target) if valid else None
        demand = (
            risk.evaluate_preview(auth, price, qty, fills, mark, prices=target["prices"])
            if valid
            else None
        )
        if demand is None:
            if active:
                await cancel_target(executor, ctx, active, broker, "REAUTHORIZE")
                return
            # A residual preview is incremental on the reconciled position.
            # A stale snapshot must not erase the already filled obligation.
            if fills and c["con_id"] not in (snapshot.get("coverage") or {}).get("contracts", ()):
                proof = entry.get("settled_at"), tuple(f["exec_id"] for f in fills)
                if ctx.get("residual_sync") != proof and not (
                    ctx.get("refreshed") and snapshot.get("complete")
                    and snapshot.get("at", "") >= entry.get("settled_at", "~")
                ):
                    if await refresh_snapshot(executor, ctx, broker, job, "residual_sync", proof):
                        return await advance_v2(executor, repo.require("jobs", identity))
                    return
                executor._position_check(job, c, snapshot)
            # An old-price estimate cannot authorize this order but still
            # informs the next probe size, including a gap beyond 10%.
            if first and main and valid and decimal(auth["initial_margin"]) * 3 > u * 4:
                qty = max(
                    floor,
                    min(qty, int(auth["n0"] * u * 4 // (decimal(auth["initial_margin"]) * 3))),
                )
            ctx.pop("probe", None)
            if ctx["timing"].get("issued"):
                ctx["timing"]["recheck"] = (
                    "reuse_boundary" if valid else "residual" if fills else "invalidated"
                )
            ctx.update(proposal=(target, session, floor), auth=None)
            if pending := ctx.get("pending_preview"):
                n, old_floor, old_session, covered = pending
                if old_session == session and covered == tuple(f["exec_id"] for f in fills):
                    if ctx.get("denied") and floor == old_floor:
                        repo.finish(job, "INSUFFICIENT_MARGIN")
                        return
                    # A retry is a fresh check, not a new grant. Never extrapolate.
                    qty = floor if n == old_floor else max(floor, min(qty, n))
            ctx.pop("denied", None)
            return await authorize(executor, ctx, broker, job, group, qty, fills)
        pressure, stress, maintenance = demand
        units = 3 * entry.get("Q", 1)
        cap = u * 4 * entry.get("Q", 1) if main else Decimal("Infinity")
        if not first and main:
            consumed = max(0, entry["Q"] - entry["q_cap"]) + filled
            cap -= 3 * decimal(entry["initial_plan_used"]) * consumed
        # A fresh preview must itself meet C, even if the latest price
        # already reduces the feasible quantity below the proportional probe.
        fresh = auth["preview_id"] != (entry.get("auth") or {}).get("preview_id")
        over_cap = fresh and decimal(auth["initial_margin"]) * units > cap
        candidate = risk.fit(
            auth,
            qty,
            view.funds,
            cap,
            view.liquidity,
            demand,
            first=fresh,
            cap_units=units,
        )
        if (
            over_cap
            or candidate < qty
            or pressure > view.funds
            or (view.liquidity is not None and maintenance > view.liquidity)
        ):
            if active:
                await cancel_target(executor, ctx, active, broker, "CAPACITY", urgent=True)
                return
            if fills and not auth["covered"] and not ctx.get("residual_probe"):
                ctx.update(residual_probe=True, auth=None)
                executor.schedule(ctx, 0)
                return
            if not over_cap and view.high > view.funds and not ctx.get("refreshed"):
                await refresh_snapshot(executor, ctx, broker, job, "refreshed")
                return
            # A numeric estimate may still be just over the ceiling after
            # downsizing on a moving book. Require a strictly smaller grant
            # and measurable progress, never submit an extrapolated amount.
            # Skip a known marginal miss on a moving, notional-based estimate.
            # Never reduce a flat per-share grant just because the quote rose.
            p0 = decimal(auth["p0"])
            im = decimal(auth["initial_margin"])
            if (
                over_cap
                and price > p0
                and candidate > floor
                and im != Decimal("2.50") * auth["n0"]
                and im % (p0 * auth["n0"]) == 0
            ):
                candidate = max(
                    floor, min(candidate, int(auth["n0"] * cap * p0 // (units * im * price)))
                )
            size_basis = (auth["p0"], pressure, maintenance)
            ctx["timing"].update(initial_margin=str(im), available=str(view.funds), candidate=candidate)
            if candidate < floor or candidate >= auth["n0"] or ctx.get("probe") == size_basis:
                repo.finish(job, "INSUFFICIENT_MARGIN")
                return
            ctx["timing"]["recheck"] = "margin_cap" if over_cap else "capacity"
            ctx["proposal"] = target, session, floor
            return await authorize(executor, ctx, broker, job, group, candidate, fills, size_basis)
        if stress > view.funds and stress > pressure:
            if active:
                await cancel_target(executor, ctx, active, broker, "MARKET_REPRICE", urgent=True)
            else:
                ctx.pop("auth", None)
                executor.schedule(ctx, 0)
            return
        pressure = stress
    else:
        pressure, maintenance = unit * qty, Decimal(0)
    if active and qty != outstanding:
        entry["resize_to"] = filled + qty
        repo.update_job(job, entry=entry)
        await cancel_target(executor, ctx, active, broker, "RESIZE", urgent=True)
        return
    if keep_basis:
        # No resize, reprice or increase while executions are still catching up.
        return
    opts = group["intent"].get("execution_options", {})
    action = choose_action(
        active,
        target,
        active["quantity"] if active else qty,
        session,
        c["exchange"] + "/" + session in opts.get("modify", []),
    )
    if action == "CANCEL":
        await cancel_target(executor, ctx, active, broker, "REPLACE")
        return
    if action not in {"NEW", "REPRICE"}:
        return
    lock = executor.issue.setdefault(id(broker), asyncio.Lock())
    if not issuing and lock.locked():
        executor.schedule(ctx, 0.005)
        return
    entry.pop("observe_after", None)
    entry.setdefault("Q", qty)
    entry.setdefault(
        "initial_plan_used", str(max(Decimal(0), decimal(auth["initial_margin"]))) if auth else "0"
    )
    entry.update(q_cap=filled + qty, effective_qty=filled, entry_cost=str(cost), auth=auth)
    commitments = group.get("commitments", {}).copy()
    old = commitments.get(role, {}) if active else {}
    accepted = dict(amounts=dict(funds=str(pressure), maintenance=str(maintenance)))
    pressure = max(pressure, decimal(old.get("funds", 0)))
    maintenance = max(maintenance, decimal(old.get("maintenance", 0)))
    commitments[role] = dict(funds=str(pressure), maintenance=str(maintenance))
    if cash:
        commitments[role]["already_spent"] = accepted["amounts"]["already_spent"] = str(cost)
    updated = dict(group, commitments=commitments, fee_reserve_usd=str(fee))
    if main:
        exposure = cost + qty * unit
        if active:
            exposure = max(exposure, decimal(group["main_exposure"]))
        plan = dict(main_quantity=entry["Q"], main_cap=str(u))
        hold = Decimal(0)
        if hedged:
            hp = ctx.get("hedge_price")
            if hc := ctx.get("hedge"):
                hq = executor.external_book(hc["con_id"], ctx["reader"].quote_snapshot(hc))
                hs = group["legs"][1]["side"]
                if valid_quote_side(hq, hs, profile.strategy.quote_max_age_seconds):
                    hp = hq["ask" if hs == "BUY" else "bid"]
            rate = Decimal(1) if cash else Decimal(".66")
            amount = min(hard, ratio * exposure)
            available = max(Decimal(0), view.funds - pressure) / rate
            h = risk.hedge_size(exposure, ratio, hard, decimal(hp), available) if hp else 0
            hold = decimal(hp) * h * rate if hp else min(available, amount) * rate
            plan.update(
                hedge_quantity=h, hedge_price=str(hp) if hp else None, hedge_target=str(amount)
            )
            commitments["HOLD"] = dict(funds=str(hold))
        accepted.update(
            nominal=str(cost + qty * unit),
            budget=str(cost + qty * unit + fee + (hold if cash else 0)),
        )
        updated.update(
            plan=plan,
            main_exposure=str(exposure),
            budget_usd=str(exposure + fee + (hold if cash else 0)),
            hedge_grant_usd=str(hard),
            risk_policy=dict(group["risk_policy"], cycle_id=cycle["cycle_id"]),
        )
    else:
        commitments.pop("HOLD", None)
    data = dict(
        target,
        execution_version=2,
        side=side,
        quantity=qty,
        order_type="LMT",
        session=session,
        contract=c,
        quote=quote,
        number=job.get("generation", 0),
        generation=job.get("generation", 0),
        rules=ctx["rules"],
        main_notional_usd=job.get("main_notional_usd"),
    )
    if active:
        data["accepted"] = accepted
    async with nullcontext() if issuing else lock:
        if not active:
            ctx["timing"]["pre_commit"] = time.monotonic()
        try:
            a = repo.commit_action(
                job,
                updated,
                data,
                active,
                entry,
                view,
                cycle,
                broker.profile.client_id,
                max(broker.next_id, getattr(broker, "last_issued", -1) + 1),
                ctx["generation"],
                now,
                timing=None if active else ctx["timing"],
            )
        except ActionChanged:
            return
        if not a:
            executor.schedule(ctx, 0.005)
            return
        executor.remember_order(a)

        def equivalent(latest):
            # Only the slow path for a price change during the durable commit.
            # Never substitute a quote from a retired/current own order.
            if active and any(decimal(latest.get(field) or 0) == p for p in versions(active)):
                return False
            if (c["con_id"], field) in executor.retired:
                return False
            updated_target = te.price_target(
                latest,
                side,
                session if main else "RTH",
                ctx["rules"],
                profile.strategy.quote_max_age_seconds,
                time.time(),
                (entry.get("anchor") or {}).get("limit"),
            )
            if not updated_target or any(
                updated_target[k] != target[k] for k in ("limit_price", "mode", "sizing_price")
            ):
                return False
            if cash:
                return True
            changed = risk.evaluate_preview(
                auth,
                price,
                qty,
                fills,
                risk.market_move(auth, updated_target),
                prices=updated_target["prices"],
            )
            return bool(changed and changed[1] <= pressure and changed[2] <= maintenance)

        def fence():
            # Failures on the pre-call side have a definite NOT_SENT
            # outcome. Once placeOrder is entered we must reconcile.
            try:
                if getattr(ctx["reader"], "connection_generation", 0) != ctx["reader_gen"]:
                    return False
                if hasattr(ctx["reader"], "quote_snapshot"):
                    reader = ctx["reader"]
                    source = getattr(reader, "session", reader)
                    latest = (getattr(source, "target_snapshot", None) or reader.quote_snapshot)(c)
                    if not latest or latest.get("generation") != quote.get("generation"):
                        return False
                    required = (
                        ("bid", "ask")
                        if main and session != "RTH"
                        else ("ask" if side == "BUY" else "bid",)
                    )
                    if any(
                        not valid_quote_side(
                            latest,
                            "BUY" if k == "ask" else "SELL",
                            profile.strategy.quote_max_age_seconds,
                        )
                        for k in required
                    ):
                        return False
                    if (
                        any(latest.get(k) != quote.get(k) for k in required)
                        or latest.get("unpaired") != quote.get("unpaired")
                    ) and not equivalent(latest):
                        return False
                if not repo.send_allowed(a, view.revision + 1):
                    return False
            except Exception as exc:
                ctx["fence_error"] = exc
                return False
            t = executor.journal.clock()
            return (
                t < end
                and (not main or (now < cut) == (t < cut))
                and ctx["generation"] == getattr(broker, "connection_generation", 0)
                and (not auth or auth["preview_id"] not in getattr(broker, "invalid_previews", ()))
                and account not in executor.callback_faults
                and not repo.spill.pending
                and not (repo.appending and any(k == account for k, _ in tuple(repo.appending)))
                and executor.cursor >= repo.event_heads.get(account, 0)
                and not ctx.get("cancel")
                and not ctx.get("closed")
            )

        timing = ctx["timing"]
        timing["committed"] = time.monotonic()
        wire = dict(a, limit_price=target["limit_price"])
        if isinstance(broker, IbkrSession):
            result = await read_io(broker.submit, dict(wire, fence=fence, timing=timing))
        else:
            result = await read_io(broker.submit, wire) if fence() else False
        if result is False:
            ctx["unsent"] = (a, job, group, updated)
            if active and executor.journal.clock() >= min(cut, end) and now < min(cut, end):
                executor.schedule(ctx, 0)
                return
            return finish_unsent(executor, ctx)
        if not active and "submit_return" not in timing:
            timing["submit_return"] = time.monotonic()
            asyncio.get_running_loop().call_soon(
                entry_timing, ctx, a["order_id"], ctx["generation"], timing.copy()
            )
        ctx["waiting_echo"] = True
        executor.sync_cache.clear()
        executor.schedule(ctx, 1.5)


async def authorize(executor: Executor, ctx, broker, job, group, qty, fills, basis=None):
    target, session, floor = ctx["proposal"]
    ctx["pending_preview"] = qty, floor, session, tuple(f["exec_id"] for f in fills)
    ctx["timing"].update(request_qty=qty, floor=floor)
    try:
        ready = await executor.launch(
            ctx, "auth", preview(executor, broker, ctx, target, session, qty, fills, basis)
        )
    except Exception as exc:
        if not margin_denial(exc):
            raise
        return await probe_minimum(executor, ctx, job, group, broker, fills)
    if ready:
        return await advance_v2(executor, executor.repository.require("jobs", job["id"]))


async def probe_minimum(executor: Executor, ctx, job, group, broker, fills):
    qty, floor, session, covered = ctx["pending_preview"]
    ctx["auth"] = None
    if (covered != tuple(f["exec_id"] for f in fills)
            or session_changed(ctx, executor, broker, executor.journal.clock())):
        ctx.pop("pending_preview", None)
        executor.schedule(ctx, 0)
        return
    if qty == floor or not floor:
        ctx["denied"] = True
        executor.repository.finish(job, "INSUFFICIENT_MARGIN")
        return
    ctx["timing"]["recheck"] = "minimum"
    return await authorize(executor, ctx, broker, job, group, floor, fills)
