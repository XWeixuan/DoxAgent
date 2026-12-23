"""Pure price/quantity/attempt decisions, preserving the approved strategy."""

import time
import math
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation
from typing import Any

from .schema import Strategy


def decimal(value: Any) -> Decimal:
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError("non-finite execution amount")
    return result


def round_price(price: Decimal, side: str, rules: list[dict[str, Any]]) -> Decimal:
    rules = sorted(rules, key=lambda item: decimal(item["low_edge"]))
    if not rules or decimal(rules[0]["low_edge"]) > price:
        raise ValueError("PRICE_RULE_UNAVAILABLE")
    for _ in range(len(rules) + 2):
        rule = next(item for item in reversed(rules) if decimal(item["low_edge"]) <= price)
        edge, tick = decimal(rule["low_edge"]), decimal(rule["increment"])
        if tick <= 0:
            raise ValueError("invalid increment")
        rounded = (
            edge
            + ((price - edge) / tick).to_integral_value(
                rounding=ROUND_CEILING if side == "BUY" else ROUND_FLOOR
            )
            * tick
        )
        next_rule = next(item for item in reversed(rules) if decimal(item["low_edge"]) <= rounded)
        if next_rule == rule:
            return rounded
        price = rounded
    raise ValueError("unstable price rule")


def order_type(attempts: list[dict[str, Any]], session: str, leg: str = "ENTRY") -> str | None:
    if session == "CLOSED":
        return None
    if leg == "ENTRY" and len(attempts) >= 3:
        return None
    return "LMT"


def valid_quote_side(quote, side, max_age, *, now=None):
    """A streaming cache read must not turn missing/stale L1 into a valid side."""
    field = "ask" if side == "BUY" else "bid"
    if quote.get('halted') in {1, 2} or quote.get('error'):
        return False
    try:
        age = (time.time() if now is None else now) - float(quote[field + "_received_at"])
        return bool(
            quote.get("market_data_type") == 1
            and decimal(quote[field]) > 0
            and decimal(quote[field + "_size"]) > 0
            and not quote.get(field + "_pending")
            and math.isfinite(age) and 0 <= age
            and (quote.get('_continuous') is True or age <= max_age)
        )
    except (KeyError, TypeError, ValueError, InvalidOperation):
        return False


def entry_book_ready(quote, max_age):
    if not all(valid_quote_side(quote, side, max_age) for side in ("BUY", "SELL")):
        return False
    bid, ask = decimal(quote["bid"]), decimal(quote["ask"])
    return bid <= ask and (ask - bid) / ((ask + bid) / 2) < Decimal(".05")


def validate_exit_pricing(value):
    """Optional group-local manual LMT policy; offsets are fractions, not percent."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("INVALID_EXIT_PRICING")
    if value == {"mode": "MIDPOINT"}:
        return dict(value)
    if set(value) == {"mode", "offset"} and value["mode"] == "OFFSET":
        try:
            offset = decimal(value["offset"])
            if 0 <= offset <= Decimal(".005"):
                return dict(mode="OFFSET", offset=str(offset))
        except (TypeError, ValueError, InvalidOperation):
            pass
    raise ValueError("INVALID_EXIT_PRICING")


def manual_exit_parameters(pricing, quote, side, rules, max_age):
    """Return None to wait for a usable book, never fall back to aggressive pricing."""
    pricing = validate_exit_pricing(pricing)
    sides = ("BUY", "SELL") if pricing["mode"] == "MIDPOINT" else (side,)
    if not all(valid_quote_side(quote, s, max_age) for s in sides):
        return None
    reference = decimal(quote["ask" if side == "BUY" else "bid"])
    offset = decimal(pricing.get("offset", "0"))
    if pricing["mode"] == "MIDPOINT":
        bid, ask = decimal(quote["bid"]), decimal(quote["ask"])
        if bid > ask:
            return None
        cap = (bid + ask) / 2
    else:
        cap = reference * (1 + offset if side == "BUY" else 1 - offset)
    # Inward tick rounding respects the requested maximum concession.
    limit = round_price(cap, "SELL" if side == "BUY" else "BUY", rules)
    if limit <= 0:
        return None
    return dict(limit_price=str(limit), sizing_price=str(limit), raw_cap=str(cap),
                tolerance=str(offset), pricing_mode=pricing["mode"])


def price_and_quantity(
    *,
    side: str,
    kind: str,
    retry: bool,
    session: str = "EXTENDED",
    quote: dict[str, Any],
    rules: list[dict[str, Any]],
    strategy: Strategy,
    remaining_notional: Decimal | None,
    remaining_qty: int = 0,
) -> dict[str, Any]:
    reference = decimal(quote["ask" if side == "BUY" else "bid"])
    if reference <= 0:
        raise ValueError("QUOTE_UNAVAILABLE")
    # Historical profile fields remain decodable; all new orders use this policy.
    tolerance = Decimal(".005")
    cap = reference * (1 + tolerance if side == "BUY" else 1 - tolerance)
    limit = round_price(cap, side, rules) if kind == "LMT" else None
    sizing = limit if limit is not None else reference
    quantity = (
        int(max(Decimal(0), remaining_notional) // sizing)
        if remaining_notional is not None
        else remaining_qty
    )
    return {
        "quantity": quantity,
        "limit_price": str(limit) if limit is not None else None,
        "sizing_price": str(sizing),
        "raw_cap": str(cap) if limit is not None else None,
        "tolerance": str(tolerance) if limit is not None else None,
    }
