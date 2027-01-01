"""Decimal entry budgets. A preview is evidence for one leg, never a reservation."""

from dataclasses import dataclass
from decimal import ROUND_CEILING, InvalidOperation
from decimal import Decimal as D

from .independent_budget import goal
from .planning import _closest
from .strategy import decimal

ZERO = D(0)


def ceil(n):
    return int(n.to_integral_value(rounding=ROUND_CEILING))


def initial_plan(limit, nominal, unit):
    return ceil(limit / (4 * unit)), int(max(ZERO, min(limit, nominal)) // unit)


def reprice_quantity(limit, room, cost, unit, remaining):
    """Preserve an existing grant only. U is fixed across all edits and replacements."""
    gross = cost + unit * remaining
    if gross <= min(room, limit + D("30")):
        return remaining
    return min(remaining, int(max(ZERO, min(room, limit) - cost) // unit))


def hedge_size(main, ratio, hard, price, available, spent=ZERO):
    if not price or price <= 0 or main <= 0:
        return 0
    bounds = goal(main, ratio, hard)
    target = bounds["target"] - spent
    if target <= 0 or (spent and spent >= bounds["lower"] and not bounds["capped"]):
        return 0
    top = int(max(ZERO, min(available, bounds["upper"] - spent)) // price)
    return _closest(0, top, target / price) if top else 0


def price_envelope(filled, old, new, x, y):
    u, v = max(0, old - filled), max(0, new - filled)
    return max(k * x + max(0, v - k) * y for k in (0, min(u, v), u))


def margin_number(value):
    try:
        n = decimal(value)
        if abs(n) < D("1e300"):
            return n
    except (InvalidOperation, ValueError, TypeError):
        pass
    return None


FIELDS = ("initial_margin", "maintenance_margin", "equity_with_loan")


def merge_preview(rows):
    """IB can send an empty warning before the numeric OrderState."""
    merged = {}
    for row in rows:
        if row.get("reject_reason") or str(row.get("status")).lower() in {"rejected", "inactive"}:
            from .portfolio import margin_denial

            if margin_denial(row.get("reject_reason") or row.get("warning")):
                raise ValueError("INSUFFICIENT_MARGIN")
            raise ValueError("MARGIN_CHECK_REJECTED")
        for key in FIELDS:
            delta = margin_number(row.get(key + "_change"))
            before, after = (margin_number(row.get(key + s)) for s in ("_before", "_after"))
            if before is not None and after is not None:
                if delta is not None and abs(after - before - delta) > D(".02"):
                    raise ValueError("MARGIN_FIELDS_CONFLICT")
                if delta is None:
                    delta = after - before
                merged[key + "_after"] = after
            if delta is not None:
                if key in merged and abs(merged[key] - delta) > D(".02"):
                    raise ValueError("MARGIN_FIELDS_CONFLICT")
                merged[key] = delta
    if not all(k in merged for k in FIELDS):
        return None
    return {k: str(v) for k, v in merged.items()}


def market_move(auth, target):
    # A repeated side or a spread change is not proof of a new market mark.
    if not auth["mark"] or not target["mark"]:
        return None
    if not all(x and y and x > y for x, y in zip(target["sides"], auth["sides"], strict=True)):
        return None
    if auth.get("prices"):
        bid, ask = (
            decimal(p) - decimal(old)
            for p, old in zip(target["prices"], auth["prices"], strict=True)
        )
        if bid * ask <= 0:
            return None
    return decimal(target["mark"])


def flat_short(auth, price, prices):
    # A low price alone does not classify margin. Require this exact grant's
    # initial AND maintenance amounts and two live, in-tier market pairs.
    if auth.get("side") != "SELL" or not prices or not auth.get("prices"):
        return False
    ceiling = D("2.50")
    if price > ceiling or decimal(auth["p0"]) > ceiling:
        return False
    return decimal(auth["initial_margin"]) == decimal(auth["maintenance_margin"]) == ceiling * auth[
        "n0"
    ] and all(p and 0 < decimal(p) <= ceiling for p in (*auth["prices"], *prices))


def evaluate_preview(auth, price, qty, fills, mark=None, *, basis=None, prices=None):
    """For each AF/LAAF basis include only attributable uncovered amounts.
    Unknown upper bounds are independent of certain residuals. No pro-rata credit.
    """
    p0 = decimal(auth["p0"])
    s = 1 if auth["side"] == "BUY" else -1
    baseline = basis if basis is not None else auth
    initial = max(ZERO, decimal(baseline["initial_margin"]))
    loss = max(ZERO, -decimal(baseline["equity_with_loan"]))
    changed = [f for f in fills if f["exec_id"] not in auth.get("covered", ())]
    used = sum(int(decimal(f["quantity"])) for f in changed)
    flat = basis is None and flat_short(auth, price, prices)
    if qty + used > auth["n0"] or (abs(price - p0) * 10 > p0 and not flat):
        return None
    price_loss = qty * max(ZERO, s * (price - p0)) + sum(
        decimal(f["quantity"]) * max(ZERO, s * (decimal(f["price"]) - p0))
        for f in changed
        if f["exec_id"] not in baseline.get("reflected", ())
    )
    demand = initial + loss + price_loss
    stress = ZERO
    if mark and baseline.get("mark"):
        m0 = decimal(baseline["mark"])
        mark_loss = baseline.get("marked_qty", qty + used) * max(ZERO, -s * (mark - m0))
        stress = mark_loss if flat else initial * max(ZERO, mark / m0 - 1) + mark_loss
    maintenance = max(ZERO, decimal(baseline["maintenance_margin"])) + loss + price_loss
    return demand, demand + stress, maintenance


@dataclass(frozen=True)
class RiskView:
    revision: int
    nominal: D
    funds: D
    liquidity: D | None
    high: D
    anchor: dict | None = None


def fit(auth, qty, room, cap, liquidity, demand, *, first, cap_units=1):
    """Return a probe quantity only. A numeric downsize always needs verification."""
    need, stressed, maintenance = demand
    n = auth["n0"]
    i = max(ZERO, decimal(auth["initial_margin"]))
    if first and i * cap_units > cap:
        qty = min(qty, int(n * max(ZERO, cap) // (i * cap_units)))
    if need > room and need:
        qty = min(qty, int(n * max(ZERO, room) // need))
    if liquidity is not None and maintenance > liquidity and maintenance:
        qty = min(qty, int(n * max(ZERO, liquidity) // maintenance))
    return max(0, qty)


@dataclass(frozen=True)
class Charge:
    nominal: D = ZERO
    certain: D = ZERO
    unresolved: D = ZERO
    maintenance: D = ZERO
    lookahead_unresolved: D = ZERO

    def __add__(self, other):
        return Charge(
            self.nominal + other.nominal,
            self.certain + other.certain,
            self.unresolved + other.unresolved,
            self.maintenance + other.maintenance,
            self.lookahead_unresolved + other.lookahead_unresolved,
        )

    def __sub__(self, other):
        return Charge(
            self.nominal - other.nominal,
            self.certain - other.certain,
            self.unresolved - other.unresolved,
            self.maintenance - other.maintenance,
            self.lookahead_unresolved - other.lookahead_unresolved,
        )


def contribution(group, parts, covered, *, replacing=None):
    """Amount already in the account baseline is not a second reservation."""
    identity = group["id"]
    paid = sum((parts.get(k, (ZERO,) * 4)[3] for k in (identity, identity + ":hedge")), ZERO)
    fee = max(ZERO, decimal(group["fee_reserve_usd"]) - paid) if not replacing else ZERO
    nominal = decimal(group.get("main_exposure", 0)) + fee if not replacing else ZERO
    certain, unknown, future, maintenance = fee, ZERO, ZERO, ZERO
    for role, c in group.get("commitments", {}).items():
        if role == replacing or role == "HOLD" and replacing:
            continue
        amount = decimal(c["funds"])
        if c.get("closed"):
            status = covered(c)
            af, laaf = status if isinstance(status, tuple) else (status, status)
            if af and laaf:
                continue
            if c.get("unknown"):
                from .ownership import PositionReconcilePending
                raise PositionReconcilePending("LATE_FILL_MARGIN_REVIEW_REQUIRED")
            if not af:
                unknown += amount
            if not laaf:
                future += amount
        elif role != "HOLD" and group["account_type"] == "CASH":
            leg = identity if role == "MAIN" else identity + ":hedge"
            debits = parts.get(leg, (ZERO,) * 4)
            certain += max(
                ZERO, amount - max(ZERO, debits[2] - debits[3] - decimal(c.get("already_spent", 0)))
            )
        else:
            certain += amount
        maintenance += decimal(c.get("maintenance", 0))
    return Charge(nominal, certain, unknown, maintenance, future)
