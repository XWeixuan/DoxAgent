"""One registered LIVE source; failures are scoped to connections or contracts."""

import json
import os
import threading
import time
from datetime import UTC, datetime

from .data_session import PERSISTENT_QUOTE_ERRORS, MarketDataUnavailable, ReadOnlyDataSession
from .strategy import valid_quote_side


def quote_diagnostic(value, side, max_age, *, both=False):
    if value.get("_diagnostic"):
        return value["_diagnostic"]
    if value.get("error"):
        return dict(
            reason="QUOTE_REQUEST_REJECTED",
            scope="contract",
            ib_code=value.get("error_code"),
            detail=value["error"],
        )
    if value.get("halted") in {1, 2}:
        return dict(reason="QUOTE_HALTED", scope="contract")
    for direction in ("BUY", "SELL") if both else (side,):
        if valid_quote_side(value, direction, max_age):
            continue
        field = "ask" if direction == "BUY" else "bid"
        stamp = value.get(field + "_received_at")
        reason = "QUOTE_MISSING"
        if value.get("market_data_type") not in {None, 1}:
            reason = "QUOTE_NOT_REALTIME"
        elif not value.get('_continuous') and stamp is not None and time.time() - stamp > max_age:
            reason = "QUOTE_STALE"
        return dict(reason=reason, scope="contract", side=direction)
    return None


class ReadOnlyQuotes:
    read_only = True

    def __init__(self, executor, profile):
        self.executor, self.profile = executor, profile
        sources = json.loads(os.environ["IBKR_DATA_SOURCES_JSON"])
        pins = executor.journal.values("execution_account_profiles")
        profiles = [executor.repository.profile(revision) for revision in pins] + [profile]
        self.source, live = next(
            (
                (source, p)
                for source in sources
                for p in profiles
                if p.environment == "LIVE"
                and p.host == source["host"]
                and p.port == int(source["port"])
                and "realtime" in source.get("capabilities", [])
            ),
            (None, None),
        )
        if live is None:
            raise MarketDataUnavailable("LIVE_DATA_SOURCE_UNREGISTERED")
        # No write guard: inherited order operations remain fenced.
        self.session = ReadOnlyDataSession(live)
        self.lock = threading.Lock()
        self.contracts = {}
        self.resident = {}
        self.warm_cursor = 0

    @property
    def connection_generation(self):
        return self.session.connection_generation

    @property
    def healthy(self):
        return self.session.healthy

    def maintain(self):
        self.session.maintain()

    def warm(self, tickers, now):
        """One rotating qualification per maintenance tick, never a full cold sweep."""
        sessions = self.executor.sessions
        venue = sessions.market.venue(now)
        self.trim(tickers, venue)
        if tickers and venue != "CLOSED" and self.healthy:
            return self.warm_one(self.rotate(tickers), venue, now)

    def trim(self, tickers, venue):
        for symbol, contract in list(self.resident.items()):
            if symbol not in tickers or contract["exchange"] != venue:
                self.release_quote(contract, "resident")
                self.resident.pop(symbol)

    def rotate(self, tickers):
        symbols = sorted(tickers, key=lambda s: (s not in {"TQQQ", "SOXL"}, s))
        symbol = symbols[self.warm_cursor % len(symbols)]
        self.warm_cursor += 1
        return symbol

    def warm_one(self, symbol, venue, now):
        # Qualification is independent of price eligibility. Never synthesize a live lease.
        if venue == "CLOSED":
            return self.contract(symbol, "SMART")
        contract = self.contract(symbol, venue)
        old = self.resident.get(symbol)
        eligible = self.executor.sessions.classify(now, contract) != "CLOSED"
        if old and (not eligible or old["con_id"] != contract["con_id"]):
            self.release_quote(old, "resident")
            del self.resident[symbol]
        if eligible:
            if not old or self.session.quote_snapshot(contract) is None:
                self.subscribe_quote(contract, "resident")
            self.resident[symbol] = contract
        return contract

    def _call(self, operation, *args):
        try:
            return operation(*args)
        except MarketDataUnavailable as exc:
            exc.diagnostic.setdefault("data_source", self.source["name"])
            exc.diagnostic.setdefault("generation", self.session.connection_generation)
            exc.diagnostic.setdefault("client_id", self.session.client_id)
            raise
        except (ConnectionError, TimeoutError, RuntimeError, ValueError) as exc:
            detail = str(exc)
            code = None
            if detail.startswith("IBKR_"):
                prefix = detail.split(":", 1)[0].removeprefix("IBKR_")
                if prefix.isdigit():
                    code = int(prefix)
            elif detail == "CONTRACT_NOT_AVAILABLE":
                code = 200
            scope = "contract" if self.session.healthy else "connection"
            raise MarketDataUnavailable(
                "DATA_REQUEST_FAILED",
                code=code,
                scope=scope,
                detail=detail,
                data_source=self.source["name"],
            ) from exc

    def contract(self, ticker, exchange="SMART"):
        return self._call(self.session.contract, ticker, exchange)

    def _contract(self, contract):
        # Qualification cache belongs to this endpoint, never to a fallback.
        key = (contract["con_id"], contract["exchange"])
        with self.lock:
            actual = self.contracts.get(key)
        if actual is None:
            actual = self.contract(contract["symbol"], contract["exchange"])
            if actual["con_id"] != contract["con_id"]:
                raise MarketDataUnavailable("QUOTE_CONTRACT_MISMATCH", scope="contract")
            with self.lock:
                self.contracts[key] = actual
        return actual

    def pricing_snapshot(self, contract, side, *, strategy, both=False):
        value = self.session.quote_snapshot(contract) or {}
        if quote_diagnostic(value, side, strategy.quote_max_age_seconds, both=both):
            return None
        return {**value, "data_source": self.source["name"], "_diagnostic": None,
                "captured_at": datetime.now(UTC).isoformat()}

    def refresh_observed(self, contract, owner, field, after):
        # Only a missing same-side update after a deliberate withdrawal.
        actual = self._contract(contract)
        self._call(lambda: self.session.subscribe_quote(
            actual, owner, refresh=True,
            refresh_if=lambda q: q.get(field + "_received_at", 0) <= after,
        ))

    def watch_quote(self, contract, owner, *, side, strategy, both=False, deadline=None):
        actual = self._contract(contract)
        self._call(self.session.subscribe_quote, actual, owner)
        value = self.session.quote_snapshot(actual) or {}
        if not self.session.healthy:
            value["_diagnostic"] = self.session.diagnostic()
        diagnostic = quote_diagnostic(value, side, strategy.quote_max_age_seconds, both=both)
        # Missing or failed streams may need a new initial snapshot. Refresh only this contract,
        # after a bounded wait, shared by every owner; never cool down the source.
        now = time.monotonic()
        refresh = (
            diagnostic
            and diagnostic["reason"] in {"QUOTE_MISSING", "QUOTE_STALE"}
            and now - value.get("subscribed_mono", now) >= strategy.request_timeout_seconds
        )
        if value.get("error"):
            wait = (
                10
                if value.get("error_code") in PERSISTENT_QUOTE_ERRORS
                else max(1, strategy.request_timeout_seconds)
            )
            refresh = now - value.get("error_mono", now) >= wait
        if refresh and (deadline is None or now < deadline):
            observed = value.get('generation')
            def still_invalid(current):
                if current.get('generation') != observed:
                    return False
                # Callback and quote locks are held by subscribe_quote here.
                current = dict(current, _continuous=True)
                return quote_diagnostic(current, side, strategy.quote_max_age_seconds, both=both) is not None
            self._call(lambda: self.session.subscribe_quote(actual, owner, refresh=True,
                                                          refresh_if=still_invalid))
            value = self.session.quote_snapshot(actual) or {}
            diagnostic = quote_diagnostic(value, side, strategy.quote_max_age_seconds, both=both)
        if diagnostic:
            diagnostic = {
                **diagnostic,
                "data_source": self.source["name"],
                "generation": self.session.connection_generation,
                "client_id": self.session.client_id,
            }
        return {**value, "data_source": self.source["name"], "_diagnostic": diagnostic}

    def quote(self, contract, side, *, strategy=None, both=False):
        strategy = strategy or self.profile.strategy
        owner = "order:" + str(threading.get_ident())
        try:
            deadline = time.monotonic() + strategy.request_timeout_seconds
            while True:
                value = self.watch_quote(
                    contract, owner, side=side, strategy=strategy, both=both, deadline=deadline
                )
                diagnostic = value.get("_diagnostic")
                if not diagnostic:
                    return {**value, "captured_at": datetime.now(UTC).isoformat()}
                if diagnostic["reason"] == "QUOTE_REQUEST_REJECTED" or time.monotonic() >= deadline:
                    reason = diagnostic["reason"]
                    details = {**diagnostic, "data_source": self.source["name"]}
                    details.pop("reason")
                    code = details.pop("ib_code", None)
                    raise MarketDataUnavailable(
                        reason,
                        code=code,
                        **details,
                    )
                now = time.monotonic()
                wake_at = deadline
                if diagnostic["reason"] in {"QUOTE_MISSING", "QUOTE_STALE"}:
                    refresh = value.get("subscribed_mono", now) + strategy.request_timeout_seconds
                    if now < refresh < deadline:
                        wake_at = refresh
                self.session.wait_quote(contract, side, strategy.quote_max_age_seconds, both,
                                        max(0, wake_at - now))
        finally:
            self.release_quote(contract, owner)

    def attach_resident(self, contract, owner):
        """Acquire an existing L1 lease only. Miss or lock contention uses normal IO."""
        s = self.session
        key = contract["con_id"], contract["exchange"]
        if not s.quote_lock.acquire(False):
            return False
        try:
            owners = s.quote_owners.get(key)
            if (s.healthy and owners and "resident" in owners and key in s.quotes
                    and key not in s.rejections and key in s.subscriptions
                    and s.subscriptions[key]["symbol"] == contract["symbol"]):
                owners.add(owner)
                return True
            return False
        finally:
            s.quote_lock.release()

    def subscribe_quote(self, contract, owner, refresh=False):
        actual = self._contract(contract)
        self._call(lambda: self.session.subscribe_quote(actual, owner, refresh=refresh))

    def release_quote(self, contract, owner):
        self.session.release_quote(contract, owner)

    def quote_snapshot(self, contract):
        return self.session.quote_snapshot(contract)

    def current_subscription(self, contract, quote, side, strategy, *, both=False):
        """A persisted quote marker alone never proves a live subscription."""
        current = self.session.quote_snapshot(contract)
        return bool(current and not quote_diagnostic(
                        current, side, strategy.quote_max_age_seconds, both=both)
                    and current.get('generation') == quote.get('generation')
                    and current.get('request_id') == quote.get('request_id'))

    def atr_seed(self, contract, *args):
        return self._call(self.session.atr_seed, self._contract(contract), *args)

    def planning_bars(self, contract):
        return self._call(self.session.planning_bars, self._contract(contract))

    def close(self):
        self.session.close()
