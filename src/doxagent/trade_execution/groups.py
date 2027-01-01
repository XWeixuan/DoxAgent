"""MAIN then HEDGE dependencies inside the existing executor transaction."""

from __future__ import annotations

import json

from doxagent.persistent_runtime_v2.journal import encode

from .planning import ALLOCATION_POLICY_VERSION, TradingConfig, assets
from .strategy import decimal

TERMINAL = {"DONE", "FAILED"}


def active_executions(db, account, *, ticker=None, exclude="", limit=1):
    if not db.execute("SELECT 1 FROM te_meta WHERE key='active_index' AND value='1'").fetchone():
        return active_truth(db, account, ticker=ticker, exclude=exclude, limit=limit)
    sql = (
        "SELECT e.payload FROM te_active_groups g CROSS JOIN te_executions e "
        "ON e.id=g.execution_id WHERE g.account=? AND g.execution_id!=?"
    )
    args = (account, exclude)
    if ticker is not None:
        sql += " AND g.ticker=? LIMIT ?"
        args += (ticker, limit)
    return [json.loads(r[0]) for r in db.execute(sql, args)]


ACTIVE = (
    "(" + "COALESCE(json_extract(e.payload,'$.group_state'),'CLOSED')!='CLOSED' OR "
    "EXISTS(SELECT 1 FROM te_jobs j WHERE j.execution_id=e.id AND "
    "((j.leg='ENTRY' AND j.state NOT IN ('DONE','FAILED')) "
    "OR j.state='RECONCILE_REQUIRED')) OR "
    "EXISTS(SELECT 1 FROM te_jobs j JOIN te_attempts a ON a.job_id=j.id "
    "WHERE j.execution_id=e.id AND a.state NOT IN ('SETTLED','NOT_SENT')) OR "
    "EXISTS(SELECT 1 FROM te_lots l WHERE l.id IN (e.id,e.id||':hedge') AND "
    "(CAST(json_extract(l.payload,'$.remaining_qty') AS REAL)!=0 OR "
    "CAST(json_extract(l.payload,'$.unattributed_qty') AS REAL)!=0)))"
)


def active_truth(db, account, *, ticker=None, exclude="", limit=1):
    """Use durable group/order/lot state, including legacy and ambiguous orders.

    No broker calls: a CLOSED label alone cannot release an unresolved group.
    Ordinary WAIT EXIT jobs without lots do not keep a fully closed group busy.
    """
    scope = " AND e.ticker=?" if ticker is not None else ""
    params = (account, exclude, ticker) if ticker is not None else (account, exclude)
    if ticker is not None:
        params += (limit,)
    rows = db.execute(
        "SELECT e.payload FROM te_executions e WHERE e.account=? AND e.id!=?"
        + scope
        + " AND ("
        + ACTIVE[1:]
        + (" LIMIT ?" if ticker is not None else ""),
        params,
    )
    return [json.loads(r[0]) for r in rows]


def ticker_blocker(db, execution):
    return next(
        iter(active_executions(
            db, execution["account"], ticker=execution["ticker"], exclude=execution["id"]
        )), None,
    )


def initialize_execution(value, profile):
    config = TradingConfig.model_validate(
        value["intent"].get("trading_config", {"environment": profile.environment})
    )
    if config.environment != profile.environment:
        raise ValueError("ACCOUNT_ENVIRONMENT_MISMATCH")
    value.update(
        ownership_version=2,
        allocation_policy_version=ALLOCATION_POLICY_VERSION,
        group_state="OPENING",
        trading_config=config.model_dump(mode="json"),
        account_type=profile.account_type,
    )
    legs = assets(
        value["ticker"], value["intent"]["trade"]["decision"], profile.account_type, config
    )
    for leg in legs:
        leg["id"] = value["id"] if leg["role"] == "MAIN" else value["id"] + ":hedge"
    value["legs"] = legs
    return value


def job_leg(execution, job):
    return next(
        (
            leg
            for leg in execution.get("legs", [])
            if leg["id"] == job.get("leg_id", execution["id"])
        ),
        None,
    )


def save_job(db, job):
    from .exit_guard import locked
    if job['leg'] == 'EXIT' and locked(db, job['id']) and job['state'] != 'DONE':
        job['state'] = 'FAILED'
    db.execute(
        "UPDATE te_jobs SET state=?,due_at=?,payload=? WHERE id=?",
        (job["state"], job["due_at"], encode(job), job["id"]),
    )


def request_exit(db, identity, now, reason):
    row = db.execute("SELECT payload FROM te_executions WHERE id=?", (identity,)).fetchone()
    if not row:
        return
    execution = json.loads(row[0])
    if execution.get("ownership_version") != 2:
        return
    execution.update(
        exit_requested_at=execution.get("exit_requested_at", now),
        exit_reason=execution.get("exit_reason", reason),
        group_state="CLOSING",
    )
    db.execute("UPDATE te_executions SET payload=? WHERE id=?", (encode(execution), identity))
    for (payload,) in db.execute(
        "SELECT payload FROM te_jobs WHERE execution_id=?", (identity,)
    ).fetchall():
        job = json.loads(payload)
        if job["leg"] == "ENTRY" and job["state"] not in TERMINAL:
            job.update(exit_requested_at=now, due_at=now)
            if job["state"] == "WAIT_MAIN":
                job.update(state="DONE", result="FAILED", reason="POSITION_EXIT_REQUESTED")
            save_job(db, job)
        elif job["leg"] == "EXIT" and job["state"] != "DONE":
            job.setdefault("exit_requested_at", execution["exit_requested_at"])
            job.setdefault("exit_reason", execution["exit_reason"])
            if job.get("role", "MAIN") == "MAIN" and job["state"] not in {
                "ACTIVE", "RECONCILE_REQUIRED", "FAILED"
            }:
                job["due_at"] = min(now, job["due_at"])
            save_job(db, job)


def group_exit_reason(db, execution, reason):
    from .exit_guard import locked

    identity = execution["id"]
    if execution.get("ownership_version") != 2:
        raise ValueError("GROUP_EXIT_UNSUPPORTED")
    exits = [json.loads(r[0]) for r in db.execute(
        "SELECT payload FROM te_jobs WHERE execution_id=? AND leg='EXIT'", (identity,)
    )]
    exit_ids = {j["id"] for j in exits} | {
        leg["id"] + ":exit" for leg in execution.get("legs", [])
    }
    if any(j["state"] == "FAILED" for j in exits) or any(locked(db, j) for j in exit_ids):
        raise ValueError("FAILED_EXIT_REQUIRES_REVIEW")
    first_reason = execution.get("exit_reason") or next(
        (j["exit_reason"] for j in exits if j.get("exit_reason")), None
    )
    if not first_reason:
        # Plain scheduled EXIT can already own an order before a group-level
        # request exists. A later signal joins that lifecycle without relabeling it.
        started = db.execute(
            "SELECT 1 FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id "
            "WHERE j.execution_id=? AND j.leg='EXIT' AND a.state!='NOT_SENT' LIMIT 1",
            (identity,),
        ).fetchone()
        first_reason = "SESSION_CUTOFF" if started else reason
    return first_reason


def request_group_exit(repo, db, execution, now, reason, *, evidence=None):
    """Shared managed/group handoff; orders stay in the existing Executor."""
    from doxagent.exit_strategy.repository import ExitRepository

    identity = execution["id"]
    first_reason = group_exit_reason(db, execution, reason)
    managed = db.execute("SELECT payload FROM ts_positions WHERE id=?", (identity,)).fetchone()
    if managed:
        value = json.loads(managed[0])
        if (value["account"] != execution["account"]
                or not {leg["lot_id"] for leg in value["legs"]}
                <= {leg["id"] for leg in execution.get("legs", [])}):
            raise ValueError("MANAGEMENT_POSITION_GROUP_MISMATCH")
        ExitRepository(repo.journal)._request_in(
            db, identity, first_reason, now, evidence=evidence
        )
    request_exit(db, identity, now, first_reason)


def main_notional(repo, db, identity, account):
    # F/Q is immutable entry history. Only open cost participates in V2
    # hedge sizing and nominal capacity. Unwinds consume FIFO.
    row = db.execute(
        "SELECT remaining_qty FROM (SELECT json_extract(payload,'$.remaining_qty') "
        "AS remaining_qty FROM te_lots WHERE id=?) WHERE EXISTS (SELECT 1 FROM te_executions "
        "WHERE id=? AND json_extract(payload,'$.execution_version')=2)",
        (identity, identity),
    ).fetchone()
    if row:
        remaining = int(row[0])
        value = decimal(0)
        for f in reversed(repo.fills(identity + ":entry", db=db)):
            n = min(remaining, int(decimal(f["quantity"])))
            value += n * decimal(f["price"])
            remaining -= n
            if not remaining:
                break
        return value
    return sum(
        (
            decimal(f["quantity"]) * decimal(f["price"])
            for f in repo.fills(identity + ":entry", db=db)
        ),
        decimal(0),
    )


def advance(repo, identity, *, db=None, execution=None):
    if db is None:
        with repo.transaction(write=False) as connection:
            row = connection.execute("SELECT payload FROM te_executions WHERE id=?", (identity,)).fetchone()
            value = json.loads(row[0]) if row else {}
            if (value.get("allocation_policy_version") == 3 and value.get("account_type") == "MARGIN"
                    and value.get("group_state") == "OPENING" and not value.get("budget_usd")
                    and not value.get("exit_requested_at")
                    and not connection.execute("SELECT 1 FROM te_jobs j JOIN te_attempts a ON a.job_id=j.id WHERE j.execution_id=? LIMIT 1", (identity,)).fetchone()
                    and not connection.execute("SELECT 1 FROM te_lots WHERE id IN (?,?)", (identity,identity+":hedge")).fetchone()
                    and not connection.execute("SELECT 1 FROM te_jobs WHERE execution_id=? AND (leg!='ENTRY' OR state NOT IN ('READY','WAIT_MAIN')) LIMIT 1", (identity,)).fetchone()
                    and not connection.execute("SELECT 1 FROM te_cash_slots WHERE account=? AND ticker IS NOT NULL LIMIT 1", (value["account"],)).fetchone()):
                return
        with repo.transaction() as connection:
            return advance(repo, identity, db=connection)
    if execution is None:
        row = db.execute("SELECT payload FROM te_executions WHERE id=?", (identity,)).fetchone()
        if not row:
            return
        execution = json.loads(row[0])
    if execution.get("ownership_version") != 2:
        return
    jobs = {
        r[0]: json.loads(r[1])
        for r in db.execute("SELECT id,payload FROM te_jobs WHERE execution_id=?", (identity,))
    }
    if execution.get("budget_usd") and execution.get("execution_version", 1) != 2:
        base = execution.setdefault("grant_budget_usd", execution["budget_usd"])
        plan = execution["plan"]
        fills = [
            f for j in jobs.values() if j["leg"] == "ENTRY" for f in repo.fills(j["id"], db=db)
        ]
        spent = {"MAIN": decimal(0), "HEDGE": decimal(0)}
        attempts = {
            r[0]: r[1]
            for r in db.execute(
                "SELECT a.id,a.job_id FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id WHERE "
                "j.execution_id=?",
                (identity,),
            )
        }
        for fill in fills:
            job = jobs.get(attempts.get(fill["attempt_id"]))
            if job and job["leg"] == "ENTRY":
                spent[job.get("role", "MAIN")] += decimal(fill["quantity"]) * decimal(fill["price"])
        if execution.get("allocation_policy_version") == 3:
            nominal = decimal(plan["main_cap"])
            excess = max(decimal(0), spent["MAIN"] - nominal)
            execution['main_notional_excess_usd'] = str(excess)
            execution["hedge_notional_excess_usd"] = str(max(
                decimal(0), spent["HEDGE"] - decimal(execution.get("hedge_grant_usd", 0))
            ))
            execution["actual_hedge_ratio"] = (
                str(spent["HEDGE"] / spent["MAIN"]) if spent["MAIN"] else None
            )
        elif execution.get("allocation_policy_version", 1) >= 2:
            nominal = decimal(execution["nominal_budget_usd"])
            excess = max(decimal(0), sum(spent.values(), decimal(0)) - nominal)
            execution["actual_hedge_ratio"] = (
                str(spent["HEDGE"] / spent["MAIN"]) if spent["MAIN"] else None
            )
        else:
            excess = sum(
                (
                    max(decimal(0), spent[role] - decimal(plan[role.lower() + "_cap"]))
                    for role in spent
                ),
                decimal(0),
            )
        execution["budget_usd"] = str(decimal(base) + excess)
    main = jobs.get(identity + ":entry")
    if not main:
        return
    now = repo.journal.clock().isoformat()
    main_row = db.execute("SELECT payload FROM te_lots WHERE id=?", (identity,)).fetchone()
    main_lot = json.loads(main_row[0]) if main_row else None
    if main_lot and main_lot["remaining_qty"] and main_lot["scheduled_exit"] <= now:
        request_exit(db, identity, now, "SESSION_CUTOFF")
        execution.update(
            exit_requested_at=execution.get("exit_requested_at", now),
            exit_reason=execution.get("exit_reason", "SESSION_CUTOFF"),
            group_state="CLOSING",
        )
    hedge_entry = jobs.get(identity + ":hedge:entry")
    actual = None
    if (
        execution.get("execution_version") == 2
        and main["state"] in TERMINAL
        and execution.get("budget_usd")
    ):
        actual = main_notional(repo, db, identity, execution["account"]) if main_lot else decimal(0)
        execution["main_exposure"] = str(actual)
        execution["budget_usd"] = str(actual + decimal(execution["fee_reserve_usd"]))
        holds = execution.get("commitments", {})
        if (
            not actual
            or execution.get("exit_requested_at")
            or not hedge_entry
            or hedge_entry["state"] in TERMINAL
        ):
            holds.pop("HOLD", None)
        if "HOLD" in holds and (hp := execution["plan"].get("hedge_price")):
            from .risk_budget import hedge_size

            rate = decimal(1) if execution["account_type"] == "CASH" else decimal(".66")
            n = hedge_size(
                actual,
                decimal(execution["trading_config"]["hedge_ratio"]),
                decimal(execution["hedge_hard_cap_usd"]),
                decimal(hp),
                decimal(holds["HOLD"]["funds"]) / rate,
            )
            holds["HOLD"]["funds"] = str(rate * n * decimal(hp))
    if hedge_entry and hedge_entry["state"] not in TERMINAL and main["state"] in TERMINAL:
        if actual is None:
            actual = main_notional(repo, db, identity, execution["account"])
        if actual and not execution.get("exit_requested_at"):
            changed = decimal(hedge_entry.get("main_notional_usd", 0)) != actual
            if changed:
                hedge_entry.pop("target_quantity", None)
                hedge_entry.update(main_notional_usd=str(actual), due_at=now)
            if hedge_entry["state"] == "WAIT_MAIN":
                hedge_entry.update(state="READY", due_at=now)
        else:
            reason = "MAIN_NOT_FILLED" if not actual else "POSITION_EXIT_REQUESTED"
            hedge_entry.update(entry_abandoned_at=now, entry_abandon_reason=reason, due_at=now)
            busy = db.execute(
                "SELECT 1 FROM te_attempts WHERE job_id=? AND state NOT IN ('SETTLED','NOT_SENT') "
                "LIMIT 1",
                (hedge_entry["id"],),
            ).fetchone()
            if not busy:
                hedge_entry.update(state="DONE", result="FAILED", reason=reason)
        save_job(db, hedge_entry)
    if execution.get("exit_requested_at"):
        for job in jobs.values():
            if job["leg"] != "EXIT" or job["state"] in TERMINAL:
                continue
            if job.get("role", "MAIN") == "MAIN" and job["state"] not in {
                "ACTIVE", "RECONCILE_REQUIRED"
            }:
                job.update(due_at=min(now, job["due_at"]))
                save_job(db, job)
    unsettled = [
        json.loads(r[0])
        for r in db.execute(
            "SELECT a.payload FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id WHERE "
            "j.execution_id=? AND a.state NOT IN ('SETTLED','NOT_SENT')",
            (identity,),
        )
    ]
    main_busy = any(jobs[a["job_id"]].get("role", "MAIN") == "MAIN" for a in unsettled)
    main_flat = not main_lot or main_lot["remaining_qty"] == 0
    hedge_exit = jobs.get(identity + ":hedge:exit")
    if (
        hedge_exit
        and not main_flat
        and hedge_exit["state"] not in TERMINAL | {"ACTIVE", "RECONCILE_REQUIRED"}
    ):
        hedge_exit["state"] = "WAIT_MAIN"
        save_job(db, hedge_exit)
    if main_flat and not main_busy and main["state"] in TERMINAL:
        hedge_exit = jobs.get(identity + ":hedge:exit")
        if hedge_exit and hedge_exit["state"] not in TERMINAL:
            hedge_exit.update(
                state="READY" if hedge_exit["state"] == "WAIT_MAIN" else hedge_exit["state"],
                exit_requested_at=execution.get("exit_requested_at", now),
                exit_reason=execution.get("exit_reason", "MAIN_CLOSED"),
            )
            if hedge_exit["state"] not in {"ACTIVE", "RECONCILE_REQUIRED"}:
                hedge_exit["due_at"] = min(now, hedge_exit["due_at"])
            save_job(db, hedge_exit)
    leg_ids = {leg["id"] for leg in execution.get("legs", [])}
    lots = [
        json.loads(r[0])
        for r in db.execute(
            "SELECT payload FROM te_lots WHERE id IN (?,?)", (identity, identity + ":hedge")
        )
        if json.loads(r[0])["id"] in leg_ids
    ]
    execution["leg_quantities"] = {
        lot.get("role", "MAIN"): str(lot["remaining_qty"] * lot["sign"]) for lot in lots
    }
    entries_done = all(j["state"] in TERMINAL for j in jobs.values() if j["leg"] == "ENTRY")
    if (
        entries_done
        and not unsettled
        and not any(lot["remaining_qty"] or lot.get("unattributed_qty") for lot in lots)
    ):
        execution["group_state"] = "CLOSED"
    elif execution.get("group_state") == "CLOSED":
        execution.update(
            group_state="CLOSING", exit_requested_at=now, exit_reason="LATE_FILL_RECONCILED"
        )
        request_exit(db, identity, now, "LATE_FILL_RECONCILED")
    elif entries_done and not execution.get("exit_requested_at"):
        execution["group_state"] = "OPEN"
    if any(lot.get("unattributed_qty") for lot in lots):
        execution["group_state"] = "EXIT_BLOCKED"
    from .exit_guard import summary
    execution["exit_summary"] = summary(db, identity)
    db.execute("UPDATE te_executions SET payload=? WHERE id=?", (encode(execution), identity))
    from .capital import CapitalLedger

    if execution.get("account_type") == "CASH":
        CapitalLedger(repo).release_slots(db, execution["account"])


def entry_block_reason(execution, job, now, configuration=None):
    if execution.get("exit_requested_at"):
        return "POSITION_EXIT_REQUESTED"
    config = configuration if configuration is not None else execution.get("trading_config") or {}
    from .configuration import intent_trade_day

    if intent_trade_day(execution.get('intent', {}), now) in config.get("banned_semantic_dates", []):
        return "BANNED_TRADE_DAY"
    return None


def hedge_coverage(group):
    """Entry facts versus the effective main, never a new trading instruction."""
    from .risk_budget import hedge_size
    main = decimal(group.get("filled_notional", 0))
    qty = group.get("hedge_filled_qty", 0)
    spent = decimal(group.get("hedge_filled_notional", 0))
    price = spent / qty if qty else decimal(group.get("plan", {}).get("hedge_price") or 0)
    cap = decimal(group["hedge_hard_cap_usd"])
    ratio = decimal(group["trading_config"]["hedge_ratio"])
    group["actual_hedge_ratio"] = str(spent / main) if main else None
    if not price:
        group["hedge_deviation"] = dict(target=None, actual=qty)
        return
    goal = hedge_size(main, ratio, cap, price, cap)
    group["hedge_deviation"] = dict(target=goal, actual=qty, delta=qty-goal,
                                    target_usd=str(min(cap, ratio * main)))
    group["hedge_status"] = "COMPLETE" if qty == goal else "HEDGE_INCOMPLETE"


def restate_entry(repo, db, group, job, attempt, fills):
    """Called only for a settled leg changed by an execution, in events.apply."""
    from .risk_budget import evaluate_preview
    role = job["role"]
    prefix = "" if role == "MAIN" else "hedge_"
    entry = job["entry"]
    qty = entry["effective_qty"]
    target = entry.get("Q", 0)
    reason = "EFFECTIVE_FILL_RECONCILED" if qty else "CORRECTED_NO_FILL"
    result = ("FILLED" if target and qty >= target else "PARTIAL_FILLED") if qty else "FAILED"
    group.setdefault("original_" + prefix + "entry_reason", group.get(prefix + "entry_reason"))
    group.update({prefix + "filled_qty": qty, prefix + "filled_notional": entry["entry_cost"],
                  prefix + "entry_result": result, prefix + "entry_reason": reason})
    if group.get("hedge_filled_qty") or role == "HEDGE":
        hedge_coverage(group)
        if role == "HEDGE" and qty:
            result = group["hedge_entry_result"] = (
                "FILLED" if group["hedge_status"] == "COMPLETE" else "PARTIAL_FILLED")
    job.update(result=result, reason=reason)
    save_job(db, job)
    if group["account_type"] != "MARGIN":
        return
    holds = group.setdefault("commitments", {})
    if not qty:
        holds.pop(role, None)
        holds.pop(role + "_PRIOR", None)
        return
    # A receipt can arrive after zero-fill settlement dropped the live hold.
    # Keep prior residual authorization separate. Never prorate a broker estimate.
    prior = holds.get(role, {})
    basis = attempt.get("approved_pressure") or {}
    auth = entry.get("auth")
    if auth:
        preview = evaluate_preview(auth, decimal(auth["p0"]), 0, fills)
        if preview:
            basis = dict(funds=max(preview[1], decimal(basis.get("funds", 0))),
                         maintenance=max(preview[2], decimal(basis.get("maintenance", 0))))
    restored = {k: str(max(decimal(prior.get(k, 0)), decimal(basis.get(k, 0))))
                for k in ("funds", "maintenance")}
    if not basis and not prior:
        restored["unknown"] = True
    holds[role] = dict(restored, cid=attempt["contract"]["con_id"],
                       closed=repo.journal.clock().isoformat(), watermark=attempt["revision_row"])
