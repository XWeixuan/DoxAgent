"""MAIN pricing and time boundaries. Inputs are immutable snapshots, clocks explicit."""

from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR
from decimal import Decimal as D

from .strategy import decimal, valid_quote_side


def grid(price, up, rules):
    tiers = sorted((decimal(r["low_edge"]), decimal(r["increment"])) for r in rules)
    for i in reversed(range(len(tiers))):
        edge, tick = tiers[i]
        if tick <= 0:
            raise ValueError("INVALID_PRICE_INCREMENT")
        if price >= edge:
            units = ((price - edge) / tick).to_integral_value(
                rounding=ROUND_CEILING if up else ROUND_FLOOR
            )
            value = edge + units * tick
            if up and i + 1 < len(tiers):
                value = min(value, tiers[i + 1][0])
            if value > 0:
                return value
            break
    raise ValueError("PRICE_RULE_UNAVAILABLE")


def window(intent):
    start = datetime.fromisoformat(intent["released_at"])
    return start + timedelta(seconds=10), min(
        start + timedelta(seconds=35), datetime.fromisoformat(intent["expires_at"])
    )


def price_target(quote, side, session, rules, age, now, limit=None):
    buy = side == "BUY"
    if session == "CLOSED" or not valid_quote_side(quote, side, age, now=now):
        return None
    both = valid_quote_side(quote, "SELL" if buy else "BUY", age, now=now)
    if not both and session != "RTH":
        return None
    ask = decimal(quote["ask"]) if both or buy else None
    bid = decimal(quote["bid"]) if both or not buy else None
    if both and bid > ask:
        return None
    active = session == "RTH" or (not quote.get("unpaired") and 40 * (ask - bid) < ask + bid)
    if active:
        raw = ask * D("1.005") if buy else bid * D(".995")
    else:
        discount = min((ask - bid) / 5, ask * D(".13"))
        raw = bid / (1 - discount / (ask - discount)) if buy else ask - discount
    price = grid(raw, active == buy, rules)
    if limit is not None:
        price = (min if buy else max)(price, grid(decimal(limit), not buy, rules))
    return dict(
        limit_price=str(price),
        sizing_price=str(price if buy else max(price, bid)),
        raw_cap=str(raw),
        mode="ACTIVE" if active else "PASSIVE",
        mark=str((ask + bid) / 2) if both else None,
        seq=quote.get("seq"),
        prices=[str(bid) if bid else None, str(ask) if ask else None],
        sides=[quote.get(k + "_received_at") for k in ("bid", "ask")],
    )


def boundary(cut, now, entry, fills, side, rules, candidate, *, observed):
    """A missing durable cut cannot be replaced by a post-crash quote."""
    old = entry.get("anchor") or {}
    qty = 0
    cost = D(0)
    for fill in fills:
        stamp = datetime.fromisoformat(fill["time"])
        if stamp + timedelta(seconds=fill.get("precision_s", 0)) <= cut and stamp < cut:
            n = int(decimal(fill["quantity"]))
            qty += n
            cost += n * decimal(fill["price"])
    total = entry.get("Q")
    if qty and (not total or qty >= total):
        return None
    if old and old.get("status") not in {"NO_PRICE_AT_CUT", "FIXED"}:
        return None
    if old.get("status") == "FIXED" and not (old.get("price") and old.get("limit")):
        return None
    if not old and not observed:
        return None
    if qty:
        price, source = cost / qty, "VWAP"
    elif old.get("status") == "FIXED":
        if old.get("source") == "VWAP" and not old.get("zero_price"):
            return None
        price, source = decimal(old.get("zero_price") or old["price"]), "QUOTE"
    elif observed and candidate:
        price, source = decimal(candidate["limit_price"]), "QUOTE"
    elif observed:
        return old or dict(status="NO_PRICE_AT_CUT", cut=cut.isoformat(), q=0)
    else:
        return None
    if old.get("source") == source and old.get("q") == qty and decimal(old["price"]) == price:
        return old
    d = min(D(".20"), D(".10") * total / (total - qty)) if qty else D(".10")
    buy = side == "BUY"
    cap = grid(price * (1 + d if buy else 1 - d), not buy, rules)
    if old.get("limit"):
        cap = (min if buy else max)(cap, decimal(old["limit"]))
    return dict(
        status="FIXED",
        source=source,
        at=now.isoformat(),
        cut=cut.isoformat(),
        price=str(price),
        q=qty,
        limit=str(cap),
        revision=old.get("revision", 0) + 1,
        zero_price=old.get("zero_price") or (str(price) if not qty else None),
        seq=old.get("seq") or (candidate or {}).get("seq"),
    )


def observation_due(worked, remaining, gap):
    return bool(gap and gap > 0 and worked >= max(5, 4 * gap) and remaining > 2 * gap)
