"""Small approved HTTP route catalogue, independent of browser authentication."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

T = TypeVar("T")

HTTP_EGRESSES = {
    "direct": None,
    "jp-standard-6": "http://doxagent-egress-clash:18080",
    "us-standard-5": "http://doxagent-egress-clash:18081",
    "nl-standard-2": "http://doxagent-egress-clash:18082",
    "de-standard-1": "http://doxagent-egress-clash:18083",
    "server-direct": "http://doxagent-egress-clash:18084",
    "tr-standard-1": "http://doxagent-egress-clash:18085",
    "sg-standard-1": "http://doxagent-egress-clash:18086",
}


def approved_routes(values: object) -> list[tuple[str, str | None]]:
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 2:
        raise ValueError("one primary and at most one approved HTTP fallback is required")
    if any(not isinstance(v, str) or v not in HTTP_EGRESSES for v in values):
        raise ValueError("unapproved HTTP route")
    return [(v, HTTP_EGRESSES[v]) for v in values]


async def transport_routes(
    send: Callable[[str | None], Awaitable[T]],
    routes: list[tuple[str, str | None]],
    transport_errors: tuple[type[Exception], ...],
) -> tuple[T, str]:
    """One primary and one fallback; caller owns a single total deadline.

    HTTP status handling stays outside send, so 403/429 never rotate routes.
    """
    for attempt, (name, proxy) in enumerate(routes):
        try:
            return await send(proxy), name
        except transport_errors:
            if attempt == len(routes) - 1:
                raise
            await asyncio.sleep(0.2)
    raise ValueError("empty HTTP route list")


# Same official listing / article checked over both paths. Match the configured
# route too: an operator override, a redirect or another purpose is not proof.
_VERIFIED = {
    # (source or IR endpoint, host, purpose, configured): (preferred, standby)
    **{(key, host, purpose, current): ("direct", current)
       for key, host, current, purposes in (
           ("intc.press", "www.intc.com", "us-standard-5", ("collector", "body")),
           ("onds.press", "ir.ondas.com", "us-standard-5", ("collector", "body")),
           ("rklb.updates", "rocketlabcorp.com", "sg-standard-1", ("collector", "body")),
           ("coin.blog", "contentful.coinbase.com", "us-standard-5", ("collector",)),
           ("asts.press", "www.accessnewswire.com", "us-standard-5", ("collector",)),
           ("asts.custom", "feeds.issuerdirect.com", "us-standard-5", ("collector",)),
           ("cointelegraph_crypto", "cointelegraph.com", "sg-standard-1", ("collector",)),
           ("cftc_press_releases", "www.cftc.gov", "us-standard-5", ("collector",)),
           ("cftc_trading_rules", "www.cftc.gov", "us-standard-5", ("collector",)),
       ) for purpose in purposes},
    ("coin.blog", "contentful.coinbase.com", "body", "us-standard-5"): ("direct",),
    ("theblock_crypto", "www.theblock.co", "collector", "us-standard-5"): ("us-standard-5", "direct"),
    ("wccftech_hardware", "wccftech.com", "collector", "us-standard-5"): ("jp-standard-6", "tr-standard-1"),
    ("mu.newsroom", "investors.micron.com", "body", "us-standard-5"): ("us-standard-5", "tr-standard-1"),
    ("mu.ir", "investors.micron.com", "body", "us-standard-5"): ("us-standard-5", "tr-standard-1"),
    ("quantum_zeitgeist", "quantumzeitgeist.com", "collector", "jp-standard-6"): ("jp-standard-6", "direct"),
    ("canary_media", "www.canarymedia.com", "collector", "sg-standard-1"): ("sg-standard-1", "direct"),
}


class VerifiedRoutes:
    """Passive failover on the next scheduled request, never a new retry."""
    def __init__(self):
        self.down_until = {}

    def select(self, key):
        paths = _VERIFIED.get(key)
        if paths is None:
            return key[-1]
        now = time.monotonic()
        return next((p for p in paths if self.down_until.get((key, p), 0) <= now), paths[0])

    def failed(self, key, route, exc):
        paths = _VERIFIED.get(key, ())
        if len(paths) < 2 or route not in paths:
            return
        error = getattr(exc, "reason", exc)
        # No read timeout, origin status (including 403/429), TLS or parse error.
        if (getattr(exc, "code", None) not in {5, 6, 7, 97}
                and not isinstance(error, ConnectionRefusedError)
                and "tunnel connection failed" not in str(error).lower()
                and "connect tunnel failed" not in str(error).lower()):
            return
        self.down_until[key, route] = time.monotonic() + 60
        logging.getLogger(__name__).warning("publisher_connect_failed source=%s host=%s role=%s route=%s",
                                            *key[:3], route)
