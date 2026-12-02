"""Version 3 MARGIN reservations; reuses jobs, fills and the existing writer."""

import json
from decimal import Decimal as D

from .planning import AllocationError, _closest
from .strategy import decimal

ZERO = D(0)


def goal(main, ratio, cap):
    raw = main * ratio
    return dict(
        requested=raw,
        target=min(raw, cap),
        capped=raw > cap,
        lower=max(ZERO, (ratio - D(".10")) * main),
        upper=min(cap, (ratio + D(".10")) * main),
    )


def increment(main, ratio, cap, price, spent=ZERO):
    from decimal import ROUND_CEILING, ROUND_FLOOR

    g = goal(main, ratio, cap)
    if main <= 0:
        raise AllocationError("HEDGE_UNREPRESENTABLE_AFTER_PARTIAL")
    if spent >= cap and spent > 0:
        return 0
    if g["capped"]:
        qty = int(max(ZERO, cap - spent) // price)
        if qty or spent:
            return qty
    elif spent > g["upper"]:
        return 0  # Known fills remain owned; never reverse to repair a price improvement.
    elif spent > 0 and spent >= g["lower"]:
        return 0
    else:
        lo = max(1, int(((g["lower"] - spent) / price).to_integral_value(rounding=ROUND_CEILING)))
        hi = int(((g["upper"] - spent) / price).to_integral_value(rounding=ROUND_FLOOR))
        if lo <= hi:
            return _closest(lo, hi, (g["target"] - spent) / price)
    raise AllocationError("HEDGE_UNREPRESENTABLE_AFTER_PARTIAL")


def pair(main_cap, hedge_cap, ratio, main_price, hedge_price):
    for qty in range(int(main_cap // main_price), 0, -1):
        try:
            hedge = increment(qty * main_price, ratio, hedge_cap, hedge_price)
        except AllocationError:
            continue
        if hedge:
            return dict(main_quantity=qty, hedge_quantity=hedge, main_cap=str(main_cap))
    raise AllocationError("NO_VALID_INTEGER_COMBINATION")


def spent(repo, db, group, fills=None):
    jobs = {
        r[0]: json.loads(r[1])
        for r in db.execute("SELECT id,payload FROM te_jobs WHERE execution_id=?", (group["id"],))
    }
    attempts = {
        r[0]: r[1]
        for r in db.execute(
            "SELECT a.id,a.job_id FROM te_attempts a JOIN te_jobs j ON j.id=a.job_id "
            "WHERE j.execution_id=?",
            (group["id"],),
        )
    }
    result = dict(MAIN=ZERO, HEDGE=ZERO)
    for fill in repo._effective_fills(db, group["account"]) if fills is None else fills:
        j = jobs.get(attempts.get(fill["attempt_id"]))
        if j and j["leg"] == "ENTRY":
            result[j.get("role", "MAIN")] += decimal(fill["quantity"]) * decimal(fill["price"])
    return result


def usage(repo, db, group, fills=None):
    actual = spent(repo, db, group, fills)
    main = max(decimal(group.get("plan", {}).get("main_cap", group["budget_usd"])), actual["MAIN"])
    main += decimal(group.get("fee_reserve_usd", 0))
    hedge_job = db.execute(
        "SELECT state FROM te_jobs WHERE id=?", (group["id"] + ":hedge:entry",)
    ).fetchone()
    busy = db.execute(
        "SELECT 1 FROM te_attempts WHERE job_id=? AND state NOT IN ('SETTLED','NOT_SENT') LIMIT 1",
        (group["id"] + ":hedge:entry",),
    ).fetchone()
    hedge = actual["HEDGE"]
    if hedge_job and (hedge_job[0] not in {"DONE", "FAILED"} or busy):
        reserve = group.get("hedge_grant_usd")
        if reserve is None:
            reserve = group.get("nominal_budget_usd", group["budget_usd"])
        hedge = max(hedge, decimal(reserve))
    return main, hedge


def hedge_room(repo, db, execution):
    from .capital import CapitalLedger

    fills = repo._effective_fills(db, execution["account"])
    used = sum(
        (
            usage(repo, db, g, fills)[1]
            for g in CapitalLedger.groups(db, execution["account"], execution["id"])
            if g["ticker"] == execution["ticker"]
        ),
        ZERO,
    )
    return max(ZERO, decimal(execution["hedge_hard_cap_usd"]) - used)


def capacity(ledger, db, execution, equity):
    groups = ledger.groups(db, execution["account"], execution["id"])
    if execution["ticker"] not in {g["ticker"] for g in groups} and len(
        {g["ticker"] for g in groups}
    ) >= ledger.ticker_limit(db, execution):
        return ZERO
    locked = own = ZERO
    fills = ledger.repo._effective_fills(db, execution["account"])
    for g in groups:
        main, _ = usage(ledger.repo, db, g, fills)
        locked += main
        if g["ticker"] == execution["ticker"]:
            own += max(ZERO, main - decimal(g.get("fee_reserve_usd", 0)))
    equity = min(equity, ledger.equity(execution["account"], "MARGIN", db=db))
    limit = decimal(execution["main_limit_usd"])
    fee = decimal(execution.get("fee_reserve_usd", 0))
    return max(ZERO, min(limit - own, equity - locked - fee))


def prepare(repo, db, execution, job, data, cycle):
    from . import groups
    from .capital import CapitalLedger

    ratio = decimal(execution["trading_config"]["hedge_ratio"])
    has_hedge = any(leg["role"] == "HEDGE" for leg in execution["legs"])
    if not execution.get("budget_usd"):
        limit = decimal(execution["main_limit_usd"])
        hard = decimal(execution["hedge_hard_cap_usd"])
        fee = max(
            D(2 if has_hedge else 1),
            (limit + (min(ratio * limit, hard) if has_hedge else ZERO)) * D(".001"),
        )
        execution["fee_reserve_usd"] = str(fee)
        main_cap = capacity(CapitalLedger(repo), db, execution, decimal(cycle["equity"]))
        hc = (
            min(hedge_room(repo, db, execution), (ratio + D(".10")) * main_cap)
            if has_hedge
            else ZERO
        )
        if main_cap <= 0:
            raise AllocationError("PORTFOLIO_CAPACITY_EXHAUSTED")
        plan = (
            pair(
                main_cap,
                hc,
                ratio,
                decimal(data["sizing_price"]),
                decimal(data["hedge_plan"]["sizing_price"]),
            )
            if has_hedge
            else dict(
                main_quantity=int(main_cap // decimal(data["sizing_price"])), main_cap=str(main_cap)
            )
        )
        if (
            not plan["main_quantity"]
            or plan["main_quantity"] * decimal(data["sizing_price"])
            < main_cap
            * repo.profile(execution["profile_revision"]).strategy.min_entry_notional_ratio
        ):
            raise AllocationError("PORTFOLIO_CAPACITY_EXHAUSTED")
        execution.update(
            plan=plan,
            budget_usd=str(main_cap + fee),
            grant_budget_usd=str(main_cap + fee),
            hedge_grant_usd=str(hc),
            nominal_budget_usd=str(main_cap + hc),
            group_state="OPENING",
        )
    actual = spent(repo, db, execution)
    role = job.get("role", "MAIN")
    price = decimal(data["sizing_price"])
    if role == "MAIN":
        cap = decimal(execution["plan"]["main_cap"])
        filled = sum(decimal(f["quantity"]) for f in repo.fills(job["id"]))
        quantity = min(
            execution["plan"]["main_quantity"] - int(filled),
            int(max(ZERO, cap - actual["MAIN"]) // price),
        )
    else:
        main = actual["MAIN"]
        cap = min(hedge_room(repo, db, execution), (ratio + D(".10")) * main)
        execution.update(
            hedge_grant_usd=str(cap),
            nominal_budget_usd=str(decimal(execution["plan"]["main_cap"]) + cap),
        )
        quantity = increment(main, ratio, cap, price, actual["HEDGE"])
        job["main_notional_usd"] = str(main)
        job["planning_diagnostic"] = {
            k: str(v) if isinstance(v, D) else v for k, v in goal(main, ratio, cap).items()
        }
    execution.setdefault("allocation_diagnostics", {})[role] = job.get("planning_diagnostic", {})
    db.execute(
        "UPDATE te_executions SET payload=? WHERE id=?", (json.dumps(execution), execution["id"])
    )
    groups.save_job(db, job)
    if quantity <= 0:
        return None, "HEDGE_TARGET_SATISFIED" if role == "HEDGE" else "PORTFOLIO_CAPACITY_EXHAUSTED"
    job.update(
        grant_usd=str(cap),
        reserved_open_usd=str(max(ZERO, cap - actual[role])),
        cycle_id=cycle["cycle_id"],
    )
    groups.save_job(db, job)
    return {
        **data,
        "quantity": quantity,
        "cycle_id": cycle["cycle_id"],
        "main_notional_usd": job.get("main_notional_usd"),
    }, None


def submit_allowed(repo, db, execution, job, attempt):
    from .strategy import valid_quote_side

    profile = repo.profile(execution["profile_revision"])
    if not valid_quote_side(
        attempt.get("quote", {}), attempt["side"], profile.strategy.quote_max_age_seconds
    ):
        return False
    actual = spent(repo, db, execution)
    role = job.get("role", "MAIN")
    cap = decimal(execution["plan"]["main_cap"] if role == "MAIN" else execution["hedge_grant_usd"])
    amount = decimal(attempt["quantity"]) * decimal(attempt["sizing_price"])
    if role == "MAIN":
        filled_qty = db.execute(
            "SELECT COALESCE(SUM(CAST(qty AS INTEGER)),0) FROM te_allocations "
            "WHERE lot_id=? AND kind='ENTRY'",
            (job.get("leg_id", execution["id"]),),
        ).fetchone()[0]
        if filled_qty + attempt["quantity"] > execution["plan"]["main_quantity"]:
            return False
    if actual[role] + amount > cap:
        return False
    if role == "HEDGE":
        g = goal(actual["MAIN"], decimal(execution["trading_config"]["hedge_ratio"]), cap)
        if not g["capped"] and actual["HEDGE"] > 0 and actual["HEDGE"] >= g["lower"]:
            return False
        if not g["capped"] and actual["HEDGE"] + amount > g["upper"]:
            return False
        if amount > hedge_room(repo, db, execution) - actual["HEDGE"]:
            return False
    return True
