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


def pair(main_cap, hedge_cap, ratio, main_price, hedge_price, *, maximum=None):
    start = int(main_cap // main_price)
    for qty in range(start if maximum is None else min(start, maximum), 0, -1):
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


def main_commitment(repo, db, group, fills):
    # Historical combined grants remain frozen and conservatively occupied.
    if group.get("allocation_policy_version") != 3:
        return decimal(group["budget_usd"])
    actual = spent(repo, db, group, fills)["MAIN"]
    fee = decimal(group.get("fee_reserve_usd", 0))
    return max(decimal(group["budget_usd"]), actual + fee)


def capacity(ledger, db, execution, equity, fills=None):
    groups = ledger.groups(db, execution["account"], execution["id"])
    if any(g["ticker"] == execution["ticker"] for g in groups):
        return ZERO
    if len({g["ticker"] for g in groups}) >= ledger.ticker_limit(db, execution):
        return ZERO
    fills = ledger.repo._effective_fills(db, execution["account"]) if fills is None else fills
    locked = sum((main_commitment(ledger.repo, db, g, fills) for g in groups), ZERO)
    equity = min(equity, ledger.equity(execution["account"], "MARGIN", db=db, fills=fills))
    limit = decimal(execution["main_limit_usd"])
    fee = decimal(execution.get("fee_reserve_usd", 0))
    return max(ZERO, min(limit, equity - locked - fee))


def fee_reserve(limit, hard, ratio, has_hedge):
    nominal = limit + (min(ratio * limit, hard) if has_hedge else ZERO)
    return max(D(2 if has_hedge else 1), nominal * D(".001"))


def downsize_short(attempt, execution, filled, used, minimum):
    """Reprice only quantities, using this reservation's inputs, never another quote."""
    cap = decimal(execution["short_margin_cap_usd"])
    price = decimal(attempt["sizing_price"])
    ratio = decimal(execution["trading_config"]["hedge_ratio"])
    hard = decimal(execution["hedge_hard_cap_usd"])
    reference = execution["plan"].get("hedge_price")
    hedge = min(hard, (ratio + D(".10")) * cap) if reference else ZERO
    fee = fee_reserve(cap, hard, ratio, bool(reference))
    qty = min(attempt["quantity"], int(max(ZERO, cap - used) // price))
    plan = dict(main_cap=str(cap), main_quantity=filled + qty)
    reason = None
    if not qty:
        reason = "PORTFOLIO_CAPACITY_EXHAUSTED" if filled else "BELOW_ONE_SHARE"
    if reference:
        plan["hedge_price"] = reference
        try:
            if filled:
                plan["hedge_quantity"] = increment(used + qty * price, ratio, hedge, decimal(reference))
            elif qty:
                plan.update(pair(cap, hedge, ratio, price, decimal(reference), maximum=qty))
                qty = plan["main_quantity"]
        except AllocationError as exc:
            # A historical planning price is not an admission veto on a partial retry.
            if not filled:
                reason = str(exc)
    if not filled and not reason and qty * price < cap * minimum:
        reason = "PORTFOLIO_CAPACITY_EXHAUSTED"
    grant = cap + fee
    updates = dict(plan=plan, fee_reserve_usd=str(fee), grant_budget_usd=str(grant),
                   budget_usd=str(max(cap, used) + fee), hedge_grant_usd=str(hedge),
                   nominal_budget_usd=str(cap + hedge))
    return updates, qty, reason


def prepare(repo, db, execution, job, data, cycle, *, fills=None, profile=None):
    from . import groups
    from .capital import CapitalLedger

    ratio = decimal(execution["trading_config"]["hedge_ratio"])
    has_hedge = any(leg["role"] == "HEDGE" for leg in execution["legs"])
    if not execution.get("budget_usd"):
        limit = decimal(execution["main_limit_usd"])
        hard = decimal(execution["hedge_hard_cap_usd"])
        fee = fee_reserve(limit, hard, ratio, has_hedge)
        execution["fee_reserve_usd"] = str(fee)
        main_cap = capacity(CapitalLedger(repo), db, execution, decimal(cycle["equity"]), fills)
        hc = (
            min(decimal(execution["hedge_hard_cap_usd"]), (ratio + D(".10")) * main_cap)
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
            * (profile or repo.profile(execution["profile_revision"])).strategy.min_entry_notional_ratio
        ):
            raise AllocationError("PORTFOLIO_CAPACITY_EXHAUSTED")
        if has_hedge and execution.get("short_margin_cap_usd"):
            plan["hedge_price"] = data["hedge_plan"]["sizing_price"]
        execution.update(
            plan=plan,
            budget_usd=str(main_cap + fee),
            grant_budget_usd=str(main_cap + fee),
            hedge_grant_usd=str(hc),
            nominal_budget_usd=str(main_cap + hc),
            group_state="OPENING",
        )
    actual = spent(repo, db, execution, fills)
    role = job.get("role", "MAIN")
    price = decimal(data["sizing_price"])
    if role == "MAIN":
        cap = decimal(execution["plan"]["main_cap"])
        ids = {r[0] for r in db.execute("SELECT id FROM te_attempts WHERE job_id=?", (job["id"],))}
        job_fills = repo.fills(job["id"]) if fills is None else (
            f for f in fills if f["attempt_id"] in ids)
        filled = sum(decimal(f["quantity"]) for f in job_fills)
        quantity = min(
            execution["plan"]["main_quantity"] - int(filled),
            int(max(ZERO, cap - actual["MAIN"]) // price),
        )
    else:
        main = actual["MAIN"]
        cap = min(decimal(execution["hedge_hard_cap_usd"]), (ratio + D(".10")) * main)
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


def submit_allowed(repo, db, execution, job, attempt, *, profile=None):
    from .strategy import valid_quote_side

    profile = profile or repo.profile(execution["profile_revision"])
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
    return True
