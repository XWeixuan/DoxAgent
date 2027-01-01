"""Official ibapi long-lived socket. Read calls are bounded; writes require account fuse.

API reference: https://www.interactivebrokers.com/docs/tws-api/
No order methods are registered with Data MCP or any model tool registry.
"""

from __future__ import annotations

import threading
import logging
import time
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .recovery import DELAYS, SnapshotChanged
from .schema import ExecutionProfile, account_fuse

INFO_CODES = {2100, 1101, 1102, 2104, 2106, 2107, 2108, 2158, 10167, 2186}


def execution_time(value: str) -> str:
    pieces = value.split()
    if len(pieces) < 2:
        raise ValueError("invalid broker execution timestamp")
    zone = pieces[2] if len(pieces) > 2 else "America/New_York"
    zone = {"US/Eastern": "America/New_York", "EST": "America/New_York"}.get(zone, zone)
    return (
        datetime.strptime(" ".join(pieces[:2]), "%Y%m%d %H:%M:%S")
        .replace(tzinfo=ZoneInfo(zone))
        .astimezone(UTC)
        .isoformat()
    )


class IbkrSession:
    def __init__(
        self, profile: ExecutionProfile, *, event_sink: Any = None, write_guard: Any = None
    ) -> None:
        self.profile = profile
        self.event_sink = event_sink or (lambda kind, payload: None)
        self.write_guard = write_guard
        self.app: Any = None
        self.thread: threading.Thread | None = None
        self.connect_lock = threading.Lock()
        self.sync_lock = threading.Lock()
        self.request_lock = threading.Lock()
        self.requests: dict[int, dict[str, Any]] = {}
        self.rule_requests: dict[int, dict[str, Any]] = {}
        self.previews = {}
        self.handshake_error = None
        self.preview_generation = None
        self.preview_ids = set()
        self.durable_reports = {}
        self.invalid_previews = set()
        self.open_started = 0
        self.last_issued = -1
        self.order_fence = None
        self.listeners = {}
        self.bidask = {}
        self.bidask_ids = {}
        self.bidask_after = {}
        self.serial = 10000
        self.ready = threading.Event()
        self.accounts_ready = threading.Event()
        self.accounts: list[str] = []
        self.next_id = 0
        self.errors: list[dict[str, Any]] = []
        self.informational_counts: dict[int, int] = {}
        self.orders: dict[int, dict[str, Any]] = {}
        self.quotes: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.quote_ids: dict[int, tuple[Any, ...]] = {}
        self.quote_lock = threading.RLock()
        # Populated only for managed Hold L1 keys. No new IB listeners or streams.
        self.close_views = {}
        self.quote_owners: dict[tuple, set[str]] = {}
        self.quote_refresh_after: dict[tuple, float] = {}
        self.contracts: dict[tuple[Any, ...], dict[str, Any]] = {}
        self.qualifying = {}
        self.positions: dict[int, str] = {}
        self.position_wakes = {}
        self.account_values: dict[str, Any] = {}
        self.portfolio: dict[int, dict[str, Any]] = {}
        self.account_event = threading.Event()
        self.position_event = threading.Event()
        self.open_event = threading.Event()
        self.completed_event = threading.Event()
        self.completed_pending = False
        self.resident_account = False
        self.account_lock = threading.RLock()
        self.account_checked = 0.0
        self.account_time = None
        self.account_loading = None
        self.account_stream_valid = False
        self.last_sync = 0.0
        self.want_settled_cash = profile.account_type == "CASH"
        self.cash_checked_at = 0.0
        self.cash_value = None
        self.cash_error = None
        self.healthy = False
        # Persisted order evidence must not alias a previous process' socket.
        self.connection_generation = time.time_ns() // 1000
        self.retry_after = 0.0
        self.connection_failures = 0

    def _emit(self, kind: Any, value: Any) -> Any:
        # Only an explicitly activated, bounded trace observes durable callback work.
        traces = {
            r.get("_trace")
            for key in tuple(self.previews)
            if (r := self.previews.get(key)) and r.get("_trace") is not None
        }
        if traces:
            from contextlib import ExitStack
            with ExitStack() as stack:
                for trace in traces:
                    stack.enter_context(trace.span("execution.callback.persist", kind=kind))
                self.event_sink(kind, value)
        else:
            self.event_sink(kind, value)

    def _report(self, kind, payload):
        # Repeated reqExecutions snapshots can deliver the same fills and fees
        # hundreds of times. Cache only successful durable appends on this socket.
        key = kind, payload["exec_id"]
        if self.durable_reports.get(key) == payload:
            return
        self._emit(kind, payload)
        if len(self.durable_reports) >= 1024 and key not in self.durable_reports:
            self.durable_reports.pop(next(iter(self.durable_reports)))
        self.durable_reports[key] = payload

    def connect(self) -> Any:
        with self.connect_lock:
            if self.app and self.app.isConnected() and self.healthy:
                return
            if time.monotonic() < self.retry_after:
                raise ConnectionError("IBKR_RECONNECT_BACKOFF")
            self.close()
            if self.thread and self.thread.is_alive():
                raise ConnectionError("IBKR_PREVIOUS_SOCKET_STILL_RUNNING")
            self.handshake_error = None
            self.ready.clear()
            self.accounts_ready.clear()
            self.accounts = []
            with self.quote_lock:
                self.quotes.clear()
                self.quote_ids.clear()
            self.orders.clear()
            self.open_started = 0
            for p in tuple(self.previews.values()):
                p["error"] = "PREVIEW_GENERATION_LOST"
                p["event"].set()
            self.preview_ids.clear()
            self.durable_reports.clear()
            self.invalid_previews.clear()
            self.bidask.clear()
            self.bidask_ids.clear()
            self.rule_requests.clear()
            self.contracts.clear()
            self.completed_pending = False
            self.completed_event.clear()
            self.account_values.clear()
            self.portfolio.clear()
            self.last_sync = 0
            self.connection_generation += 1
            self.app = self._make_app()
            try:
                self.app.connect(self.profile.host, self.profile.port, self.profile.client_id)
            except Exception:
                self.connection_failures += 1
                self.retry_after = time.monotonic() + DELAYS[min(self.connection_failures - 1, 4)]
                raise
            self.thread = threading.Thread(target=self.app.run, daemon=True, name="doxagent-ibkr")
            self.thread.start()
            timeout = self.profile.strategy.request_timeout_seconds
            deadline = time.monotonic() + timeout
            if (not self.ready.wait(timeout)
                    or not self.accounts_ready.wait(max(0, deadline - time.monotonic()))
                    or self.handshake_error or not self.app.isConnected()):
                failure = self.handshake_error
                self.close()
                self.connection_failures += 1
                self.retry_after = time.monotonic() + DELAYS[min(self.connection_failures - 1, 4)]
                raise ConnectionError(failure or "IBKR_HANDSHAKE_TIMEOUT")
            account_fuse(self.profile, self.accounts)
            self.healthy = True
            self.connection_failures = 0
            self.retry_after = 0.0
            self._emit(
                "connection",
                {
                    "generation": self.connection_generation,
                    "status": "CONNECTED",
                    "client_id": self.profile.client_id,
                },
            )

    def close(self) -> Any:
        self.healthy = False
        self.account_stream_valid = False
        self.account_loading = None
        if self.app:
            self.app.disconnect()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
            if not self.thread.is_alive():
                self.thread = None
        self.app = None

    def _request(self) -> Any:
        with self.request_lock:
            self.serial += 1
            identity = self.serial
            self.requests[identity] = {"event": threading.Event(), "rows": [], "error": None}
            return identity

    def _wait(self, identity: Any) -> Any:
        request = self.requests[identity]
        if not request["event"].wait(self.profile.strategy.request_timeout_seconds):
            raise TimeoutError("IBKR_REQUEST_TIMEOUT")
        if request["error"]:
            if request.get('error_code') == 200:
                raise ValueError('CONTRACT_NOT_AVAILABLE')
            raise RuntimeError(request["error"])
        return list(request["rows"])

    def _fuse(self) -> Any:
        if not self.app or not self.app.isConnected() or not self.healthy:
            raise ConnectionError("IBKR_DISCONNECTED")
        account_fuse(self.profile, self.accounts)
        if not self.write_guard:
            raise RuntimeError("ORDER_WRITER_NOT_OWNED")
        self.write_guard()

    def cached_terms(self, ticker, exchange):
        """Memory only. Never perform socket work or wait for a pending rule here."""
        if not self.healthy:
            return None
        c = self.contracts.get((ticker, exchange, datetime.now(UTC).date().isoformat()))
        if not c:
            return None
        try:
            index = c["valid_exchanges"].index(exchange)
            rule = self.rule_requests.get(int(c["market_rule_ids"][index]))
        except (ValueError, KeyError, TypeError, IndexError):
            return None
        if rule and rule["event"].is_set() and not rule["error"] and rule["rows"]:
            return c, list(rule["rows"])
        return None

    def contract(self, ticker: str, exchange: Any = "SMART") -> dict[str, Any]:
        self.connect()
        key = (ticker, exchange, datetime.now(UTC).date().isoformat())
        if key in self.contracts:
            return self.contracts[key]
        from concurrent.futures import Future

        with self.request_lock:
            if key in self.contracts:
                return self.contracts[key]
            pending = self.qualifying.get(key)
            if pending is None:
                self.qualifying[key] = pending = Future()
                first = True
            else:
                first = False
        if not first:
            return pending.result(timeout=self.profile.strategy.request_timeout_seconds)
        try:
            result = self._qualify(ticker, exchange)
            self.contracts[key] = result
            pending.set_result(result)
            return result
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self.request_lock:
                self.qualifying.pop(key, None)

    def _qualify(self, ticker, exchange):
        from ibapi.contract import Contract  # type: ignore[import-untyped]

        request = self._request()
        contract = Contract()
        contract.symbol, contract.secType, contract.currency, contract.exchange = (
            ticker,
            "STK",
            "USD",
            exchange,
        )
        try:
            self.app.reqContractDetails(request, contract)
            values = self._wait(request)
        finally:
            self.requests.pop(request, None)
        candidates = {
            v["con_id"]: v for v in values if v["symbol"] == ticker and v["currency"] == "USD"
        }
        if len(candidates) != 1:
            raise ValueError("CONTRACT_NOT_UNIQUE")
        result: dict[str, Any] = next(iter(candidates.values()))
        result["exchange"] = exchange
        return result

    def market_rules(self, contract: dict[str, Any]) -> list[dict[str, Any]]:
        exchanges, ids = contract["valid_exchanges"], contract["market_rule_ids"]
        if contract["exchange"] not in exchanges:
            raise ValueError("VENUE_NOT_AVAILABLE")
        index = exchanges.index(contract["exchange"])
        if index >= len(ids) or not ids[index]:
            raise ValueError("PRICE_RULE_UNAVAILABLE")
        identity = int(ids[index])
        # Market rule callbacks use the rule ID, not a generated request ID.
        with self.request_lock:
            request = self.rule_requests.setdefault(
                identity, {"event": threading.Event(), "rows": [], "error": None}
            )
            first = not request["event"].is_set() and not request.get("pending")
            if first:
                request["pending"] = True
        try:
            if first:
                self.app.reqMarketRule(identity)
            if not request["event"].wait(self.profile.strategy.request_timeout_seconds):
                raise TimeoutError("IBKR_REQUEST_TIMEOUT: market_rule")
        finally:
            if first:
                with self.request_lock:
                    request.pop("pending", None)
        if request["error"]:
            raise RuntimeError(request["error"])
        return list(request["rows"])

    def subscribe_quote(self, contract, owner, *, refresh=False):
        """Shared streaming L1; only socket setup runs on a background thread."""
        self.connect()
        self._subscribe_quote(contract, owner, refresh=refresh)

    def _subscribe_quote(self, contract, owner, *, refresh=False):
        """Caller has established/fenced the socket before taking the quote lock."""
        key = (contract["con_id"], contract["exchange"])
        with self.quote_lock:
            self.quote_owners.setdefault(key, set()).add(owner)
            if refresh and time.monotonic() >= self.quote_refresh_after.get(key, 0):
                self._cancel_quote(key)
                self.quote_refresh_after[key] = time.monotonic() + 30
            if key in self.quotes:
                return
            with self.request_lock:
                self.serial += 1
                request = self.serial
            self.quotes[key] = dict(
                market_data_type=None,
                venue=contract["exchange"],
                generation=(self.connection_generation, request),
                request_id=request,
            )
            self.quote_ids[request] = key
            self.app.reqMarketDataType(1)
            self.app.reqMktData(request, self._contract_object(contract), "", False, False, [])

    def listen(self, contract, owner, callback, quota=0):
        key = (contract["con_id"], contract["exchange"])
        with self.quote_lock:
            self.listeners.setdefault(key, {})[owner] = callback
            if (
                not quota
                or key in self.bidask
                or len(self.bidask) >= quota
                or time.monotonic() < self.bidask_after.get(key[0], 0)
                or not self.healthy
            ):
                return
            with self.request_lock:
                self.serial += 1
                req = self.serial
            self.bidask_after[key[0]] = time.monotonic() + 15
            self.bidask[key] = dict(request_id=req, generation=(self.connection_generation, req))
            self.bidask_ids[req] = key
            try:
                self.app.reqTickByTickData(req, self._contract_object(contract), "BidAsk", 0, False)
            except Exception:
                self.bidask.pop(key, None)
                self.bidask_ids.pop(req, None)

    def note_tick(self, key, value):
        if handlers := self.listeners.get(key):
            value["seq"] = value.get("seq", 0) + 1
            for callback in handlers.values():
                callback(value)

    def target_snapshot(self, contract):
        with self.quote_lock:
            book = self.quote_snapshot(contract)
            if (
                not book
                or book.get("halted") in (1, 2)
                or book.get("market_data_type") not in (None, 1)
            ):
                return book
            key = contract["con_id"], contract["exchange"]
            tick = self.bidask.get(key)
            if not tick or not self.complete_tick(tick):
                return book
            # A BidAsk packet repeats the other side. Neither a repeated side nor
            # a pending L1 price/size pair is evidence of a new external price.
            use = []
            for side in ("bid", "ask"):
                field = side + "_received_at"
                stamp = tick.get(field, 0)
                if stamp > max(book.get(field, 0), book.get(side + "_at", 0)):
                    use.append(side)
            if book.get("error") and (
                len(use) != 2
                or time.time() - tick.get("received_at", 0)
                > self.profile.strategy.quote_max_age_seconds
            ):
                return book
            if len(use) == 2:
                result = dict(tick, market_data_type=1, source="BidAsk", _continuous=True)
            else:
                result = book
                for side in use:
                    for suffix in ("", "_size", "_received_at"):
                        result[side + suffix] = tick[side + suffix]
                    result.pop(side + "_pending", None)
                    result.pop(side + "_received_mono", None)
                    result[side + "_at"] = tick[side + "_received_at"]
                    result["source"] = "BidAsk+" + side
            if len(use) == 1:
                # A mixed pair may never have traded together. Permit a tight
                # extended-hours cross only when one source attests both prices.
                other = "ask" if use[0] == "bid" else "bid"
                if (
                    tick[other] != result.get(other)
                    and tick[use[0]] != self.quotes[key].get(use[0])
                ):
                    result["unpaired"] = True
            # Retired prices must survive fallback to the lagging feed.
            for side in ("bid", "ask"):
                field = side + "_received_at"
                result[side + "_both_after"] = min(
                    self.quotes[key].get(field, 0),
                    tick.get(field, 0),
                )
            return result

    @staticmethod
    def complete_tick(value):
        from .strategy import decimal

        try:
            return (
                0 < decimal(value["bid"]) <= decimal(value["ask"])
                and decimal(value["bid_size"]) > 0
                and decimal(value["ask_size"]) > 0
            )
        except (ArithmeticError, ValueError, TypeError, KeyError):
            return False

    def _drop_bidask(self, key):
        tick = self.bidask.pop(key, None)
        if tick:
            req = tick["request_id"]
            self.bidask_ids.pop(req, None)
            if self.healthy and self.app:
                self.app.cancelTickByTickData(req)

    def _cancel_quote(self, key, *, keep_bidask=False):
        if not keep_bidask:
            self._drop_bidask(key)
        value = self.quotes.pop(key, {})
        request = value.get("request_id")
        if request is not None:
            self.quote_ids.pop(request, None)
            if self.app and self.app.isConnected():
                self.app.cancelMktData(request)

    def release_quote(self, contract, owner):
        key = (contract["con_id"], contract["exchange"])
        with self.quote_lock:
            if key in self.listeners:
                self.listeners[key].pop(owner, None)
                if not self.listeners[key]:
                    del self.listeners[key]
                    self._drop_bidask(key)
            owners = self.quote_owners.get(key, set())
            owners.discard(owner)
            if not owners:
                self.quote_owners.pop(key, None)
                self._cancel_quote(key)
                self.quote_refresh_after.pop(key, None)

    def track_close(self, contract, enabled):
        key = contract["con_id"], contract["exchange"]
        with self.quote_lock:
            if enabled:
                self.close_views.setdefault(key, (int(time.time()), None))
            else:
                self.close_views.pop(key, None)

    def _before_change(self, key):
        prior = self.close_views.get(key)
        if prior is not None:
            second = int(time.time())
            if prior[0] != second:
                self.close_views[key] = (second, self.quotes[key].copy())

    def completed_quote(self, contract, t):
        """A lock miss consumes one observation, never delays an order."""
        key = contract["con_id"], contract["exchange"]
        if not self.quote_lock.acquire(blocking=False):
            return None, None
        try:
            if not self.healthy:
                return "DOWN", None
            current = self.quotes.get(key)
            if not current:
                return "DETACHED", None

            def epoch(q):
                return q.get("generation"), q.get("request_id"), q.get("subscribed_mono")

            token = epoch(current)
            prior = self.close_views.get(key)
            if prior is None or int(time.time()) != t or prior[0] > t:
                return token, None
            value = prior[1] if prior[0] == t else current
            if not value or epoch(value) != token:
                return token, None
            return token, dict(value, _continuous=bool(getattr(self, "read_only", False)))
        finally:
            self.quote_lock.release()

    def quote_snapshot(self, contract):
        # Never reset received times on a cache read or account heartbeat.
        if not self.healthy:
            return None
        with self.quote_lock:
            value = self.quotes.get((contract["con_id"], contract["exchange"]))
            if not value:
                return None
            return dict(value, _continuous=True) if getattr(self, "read_only", False) else dict(value)

    def quote(self, contract: dict[str, Any], side: str, *, strategy: Any = None) -> dict[str, Any]:
        strategy = strategy or self.profile.strategy
        owner = "order:" + str(threading.get_ident())
        self.subscribe_quote(contract, owner)
        try:
            deadline = time.monotonic() + strategy.request_timeout_seconds
            required = "ask" if side == "BUY" else "bid"
            while time.monotonic() < deadline:
                value = self.quote_snapshot(contract) or {}
                if value.get("error"):
                    raise RuntimeError(value["error"])
                stamp = value.get(required + "_received_mono", float("-inf"))
                if (
                    value.get("market_data_type") == 1
                    and value.get(required, 0) > 0
                    and float(value.get(required + "_size", 0)) > 0
                    and not value.get(required + "_pending")
                    and 0 <= time.monotonic() - stamp <= strategy.quote_max_age_seconds
                ):
                    return {**value, "captured_at": datetime.now(UTC).isoformat()}
                time.sleep(0.02)
            self._emit(
                "quote_gap",
                dict(con_id=contract["con_id"], side=side, reason="FRESH_QUOTE_UNAVAILABLE"),
            )
            raise TimeoutError("FRESH_QUOTE_UNAVAILABLE")
        finally:
            self.release_quote(contract, owner)

    def planning_bars(self, contract):
        """A recent close may size a plan when the ETF session is closed."""
        self.connect()
        request = self._request()
        try:
            self.app.reqHistoricalData(
                request,
                self._contract_object(contract),
                "",
                "3 D",
                "1 day",
                "TRADES",
                0,
                2,
                False,
                [],
            )
            return self._wait(request)
        finally:
            self.app.cancelHistoricalData(request)
            self.requests.pop(request, None)

    def atr_seed(self, contract, side, end, bar_size="1 min"):
        """One bounded historical request; bars seed ATR, never historical MFE."""
        self.connect()
        request = self._request()
        try:
            self.app.reqHistoricalData(
                request,
                self._contract_object(contract),
                end,
                "1800 S",
                bar_size,
                side,
                0,
                2,
                False,
                [],
            )
            return self._wait(request)
        finally:
            self.app.cancelHistoricalData(request)
            self.requests.pop(request, None)

    def positions_snapshot(self) -> dict[str, Any]:
        with self.sync_lock:
            self.connect()
            self.position_event.clear()
            self.positions = {}
            self.app.reqPositions()
            try:
                if not self.position_event.wait(self.profile.strategy.request_timeout_seconds):
                    raise TimeoutError("BROKER_POSITION_SYNC_INCOMPLETE")
                return {
                    "positions": dict(self.positions),
                    "complete": True,
                    "at": datetime.now(UTC).isoformat(),
                }
            finally:
                self.app.cancelPositions()

    def sync(self) -> dict[str, Any]:
        with self.sync_lock:
            self.connect()
            try:
                return self._sync_snapshot()
            except TimeoutError as exc:
                # These responses have no request ID. Reusing this socket after
                # timeout can overlap requests or accept an old End as a new one.
                self._emit(
                    "sync_failure",
                    {
                        "error": str(exc),
                        "generation": self.connection_generation,
                        "action": "DISCONNECT_BEFORE_RETRY",
                    },
                )
                self.close()
                raise

    def _sync_snapshot(self) -> dict[str, Any]:
        started = time.monotonic()
        stages = {}
        app, generation = self.app, self.connection_generation

        def current():
            if self.app is not app or self.connection_generation != generation:
                raise SnapshotChanged("SYNC_GENERATION_LOST")

        def wait_end(event, stage, code):
            before = time.monotonic()
            ready = event.wait(self.profile.strategy.request_timeout_seconds)
            current()
            if not ready:
                raise TimeoutError(
                    f"{code}: stage={stage} generation={self.connection_generation} "
                    f"elapsed={time.monotonic() - started:.3f}s"
                )
            stages[stage] = round(time.monotonic() - before, 3)

        self.account_stream_valid = False
        self._open_witness = set()
        self.open_event.clear()
        self.open_started = time.time()
        self.position_event.clear()
        app.reqOpenOrders()
        wait_end(self.open_event, "open_orders", "BROKER_ORDER_SYNC_INCOMPLETE")
        from ibapi.execution import ExecutionFilter  # type: ignore[import-untyped]

        request = self._request()
        filt = ExecutionFilter()
        filt.acctCode = self.profile.expected_account_id
        try:
            self.requests[request]["execution_witness"] = {}
            app.reqExecutions(request, filt)
            before = time.monotonic()
            try:
                self._wait(request)
                current()
            except TimeoutError as exc:
                current()
                raise TimeoutError(
                    "IBKR_REQUEST_TIMEOUT: stage=executions "
                    f"generation={self.connection_generation}"
                ) from exc
            stages["executions"] = round(time.monotonic() - before, 3)
            with self.account_lock:
                self.positions = {}
            if self.resident_account:
                app.cancelPositions()
            app.reqPositions()
            wait_end(self.position_event, "positions", "BROKER_POSITION_SYNC_INCOMPLETE")
            if not self.resident_account:
                app.cancelPositions()
            self.account_event.clear()
            with self.account_lock:
                self.account_values = {}
                self.portfolio = {}
            if self.resident_account:
                app.reqAccountUpdates(False, self.profile.expected_account_id)
            app.reqAccountUpdates(True, self.profile.expected_account_id)
            try:
                wait_end(self.account_event, "account", "BROKER_ACCOUNT_SYNC_INCOMPLETE")
            finally:
                if not self.resident_account:
                    app.reqAccountUpdates(False, self.profile.expected_account_id)
            self.account_checked = time.monotonic()
            logging.getLogger(__name__).info("account_snapshot_ready generation=%s resident=%s", self.connection_generation, self.resident_account)
            self.account_stream_valid = self.resident_account and self.healthy and str(self.account_values.get("AccountReady","")).lower() in {"true","1"}
            if self.want_settled_cash:
                if time.monotonic() - self.cash_checked_at >= 10:
                    try:
                        self.cash_value = self.settled_cash()
                        self.cash_error = None
                    except (ValueError, RuntimeError, TimeoutError) as exc:
                        self.cash_value = None
                        self.cash_error = str(exc)
                    self.cash_checked_at = time.monotonic()
                if self.cash_value:
                    self.account_values["SettledCash"] = self.cash_value
                else:
                    self.account_values["SettledCashError"] = self.cash_error
            current()
            # Gateway can retain a global pending initialLoad after a backend
            # reconnect. Socket reconnects do not clear it. Keep current-state
            # reconciliation available without claiming missing history is empty.
            # There is no request ID or cancel API: never overlap this request,
            # and let its eventual End finish only the outstanding request.
            if not self.completed_pending:
                self.completed_event.clear()
                self.completed_pending = True
                before = time.monotonic()
                app.reqCompletedOrders(True)
                if not self.completed_event.wait(self.profile.strategy.request_timeout_seconds):
                    self._emit(
                        "sync_history_unavailable",
                        {
                            "stage": "completed_orders",
                            "generation": self.connection_generation,
                            "action": "AWAIT_OUTSTANDING_END",
                        },
                    )
                stages["completed_orders"] = round(time.monotonic() - before, 3)
            current()
            history_complete = self.completed_event.is_set()
            if history_complete:
                self.completed_pending = False
            self.last_sync = time.monotonic()
            snapshot = {
                "complete": True,
                "positions": dict(self.positions),
                "account_values": dict(self.account_values),
                "portfolio": list(self.portfolio.values()),
                "at": datetime.now(UTC).isoformat(),
                "history_complete": history_complete,
                # Ephemeral evidence from this specific completed request, not
                # a claim that the session window includes an arbitrary order.
                "_order_proof": (tuple(self._open_witness), self.requests[request]["execution_witness"]),
                "history_scope": "BROKER_SESSION_WINDOW" if history_complete else "UNAVAILABLE",
                "connection_generation": generation,
                "stage_seconds": stages,
                "informational_counts": dict(self.informational_counts),
            }
            current()
            return snapshot
        finally:
            self.requests.pop(request, None)

    def resident_snapshot(self):
        with self.account_lock:
            if (not self.resident_account or not self.healthy or not self.account_stream_valid
                    or time.monotonic() - self.account_checked >= 195):
                return None
            return dict(positions=dict(self.positions),
                        account_values={k: dict(v) if isinstance(v, dict) else v for k,v in self.account_values.items()},
                        portfolio=[dict(v) for v in self.portfolio.values()],
                        connection_generation=self.connection_generation)

    def refresh_account(self):
        """Refresh funds on the existing maintenance lane, without order history."""
        with self.sync_lock:
            if not self.healthy or not self.resident_account or not self.account_stream_valid:
                return
            if time.monotonic() - self.account_checked < 185:
                return
            with self.account_lock:
                self.account_loading = {}
            self.account_event.clear()
            self.app.reqAccountUpdates(False, self.profile.expected_account_id)
            self.app.reqAccountUpdates(True, self.profile.expected_account_id)
            if not self.account_event.wait(self.profile.strategy.request_timeout_seconds):
                self.close()
                raise TimeoutError("BROKER_ACCOUNT_SYNC_INCOMPLETE")
            with self.account_lock:
                self.account_checked = time.monotonic()
                self.account_stream_valid = self.healthy and str(self.account_values.get("AccountReady","")).lower() in {"true","1"}
            logging.getLogger(__name__).info("account_funds_refreshed generation=%s age=0", self.connection_generation)

    def settled_cash(self):
        self.connect()
        request = self._request()
        try:
            self.app.reqAccountSummary(request, "All", "SettledCash")
            rows = self._wait(request)
            usd = [
                row
                for row in rows
                if row["account"] == self.profile.expected_account_id
                and row["tag"] == "SettledCash"
                and row["currency"] == "USD"
            ]
            if not usd:
                base = [
                    row
                    for row in rows
                    if row["account"] == self.profile.expected_account_id
                    and row["tag"] == "SettledCash"
                    and row["currency"] == "BASE"
                ]
                if base:
                    proof = self._request()
                    try:
                        self.app.reqAccountSummary(proof, "All", "$LEDGER")
                        ledger = self._wait(proof)
                        if any(
                            row["account"] == self.profile.expected_account_id
                            and row["tag"] in {"Currency", "$LEDGER-Currency"}
                            and row["value"] == "USD"
                            for row in ledger
                        ):
                            usd = base
                    finally:
                        self.app.cancelAccountSummary(proof)
                        self.requests.pop(proof, None)
            if not usd:
                raise ValueError("SETTLED_USD_CASH_UNAVAILABLE")
            return {
                "value": usd[-1]["value"],
                "currency": "USD",
                "account": self.profile.expected_account_id,
                "captured_at": datetime.now(UTC).isoformat(),
                "connection_generation": self.connection_generation,
            }
        finally:
            self.app.cancelAccountSummary(request)
            self.requests.pop(request, None)

    def check_orders(self, kind):
        with self.sync_lock:
            self._fuse()
            if kind == "OPEN":
                self.open_event.clear()
                self.open_started = time.time()
                self.app.reqOpenOrders()
                if not self.open_event.wait(self.profile.strategy.request_timeout_seconds):
                    self.close()
                    raise TimeoutError("BROKER_ORDER_SYNC_INCOMPLETE")
            else:
                from ibapi.execution import ExecutionFilter

                filt = ExecutionFilter()
                filt.acctCode = self.profile.expected_account_id
                request = self._request()
                try:
                    self.app.reqExecutions(request, filt)
                    self._wait(request)
                finally:
                    self.requests.pop(request, None)

    def submit(self, attempt: dict[str, Any]) -> Any:
        if "timing" in attempt:
            attempt["timing"]["submit_thread"] = time.monotonic()
        self._fuse()
        if (
            attempt["account"] != self.profile.expected_account_id
            or attempt["client_id"] != self.profile.client_id
        ):
            raise ValueError("ACCOUNT_MISMATCH")
        from decimal import Decimal

        from ibapi.order import Order  # type: ignore[import-untyped]

        order = Order()
        order.account, order.orderRef = attempt["account"], attempt["order_ref"]
        order.action, order.orderType = attempt["side"], attempt["order_type"]
        order.totalQuantity = Decimal(attempt["quantity"])
        from .order_session import apply_order_session
        apply_order_session(order, attempt["session"], attempt["contract"])
        order.transmit = True
        if attempt["limit_price"] is not None:
            order.lmtPrice = float(attempt["limit_price"])
        from doxagent.w3_timing import mark, span
        with span("execution.submit.place_order", order_id=attempt["order_id"]):
            if attempt.get("fence") and not attempt["fence"]():
                return False
            self.last_issued = max(self.last_issued, attempt["order_id"])
            mark("execution.submit.place_order.enter", order_id=attempt["order_id"])
            if "timing" in attempt:
                attempt["timing"]["api_enter"] = time.monotonic()
            self.app.placeOrder(attempt["order_id"], self._contract_object(attempt["contract"]), order)
        self.next_id = max(self.next_id, attempt["order_id"] + 1)

    def cancel(self, attempt: dict[str, Any]) -> Any:
        self._fuse()
        if (
            attempt["account"] != self.profile.expected_account_id
            or attempt["client_id"] != self.profile.client_id
        ):
            raise ValueError("ORDER_OWNER_MISMATCH")
        from ibapi.order_cancel import OrderCancel  # type: ignore[import-untyped]

        self.app.cancelOrder(attempt["order_id"], OrderCancel())

    def what_if(self, contract, order_id, **kw):
        return self.await_preview(self.start_preview(contract, order_id, **kw))

    def start_preview(
        self,
        contract: dict[str, Any],
        order_id: int,
        *,
        side: Any = "BUY",
        price: Any = 1.0,
        quantity: int = 1,
        order_type: str = "LMT",
        session: str = "RTH",
        full=False,
        warm_generation=None,
    ) -> dict[str, Any]:
        # Broker validation only: whatIf=True cannot place a transmitted trading order.
        self._fuse()
        from decimal import Decimal

        from ibapi.order import Order

        order = Order()
        order.account = self.profile.expected_account_id
        started = time.monotonic()
        order.orderRef = f"DA-WHATIF-{order_id}"
        order.action, order.orderType = side, order_type
        if order_type == "LMT":
            order.lmtPrice = float(price)
        order.totalQuantity, order.whatIf = Decimal(quantity), True
        from .order_session import apply_order_session
        apply_order_session(order, session, contract)
        request = {"event": threading.Event(), "rows": [], "error": None}
        from doxagent.w3_timing import current_trace, mark, span
        if (trace := current_trace()) is not None:
            request["_trace"] = trace
        request.update(
            generation=self.connection_generation,
            app=self.app,
            order_id=order_id,
            full=full,
            deadline=time.monotonic() + self.profile.strategy.request_timeout_seconds,
        )
        self.preview_ids.add(order_id)
        self.previews[order_id] = request
        self.last_issued = max(self.last_issued, order_id)
        try:
            request["thread_time"] = started
            request["issue_time"] = time.monotonic()
            with span("execution.what_if.place_order", order_id=order_id):
                mark("execution.what_if.place_order.enter", order_id=order_id)
                if warm_generation is not None:
                    if not (order.whatIf is True and order.totalQuantity == 1
                            and order.action == "BUY" and order.orderType == "LMT"
                            and order.tif == "DAY" and contract["symbol"] == "TQQQ"
                            and contract["exchange"] == "SMART" and contract["currency"] == "USD"
                            and contract["con_id"] == 72539702 and order.lmtPrice > 0
                            and self.connection_generation == warm_generation
                            and self.account_stream_valid and request["app"] is self.app):
                        raise ValueError("WARM_PREVIEW_FENCE")
                self.preview_generation = self.connection_generation
                instrument = self._contract_object(contract)
                try:
                    request["app"].placeOrder(order_id, instrument, order)
                except Exception as exc:
                    exc.preview_api_entered = True
                    raise
                request["issue_return"] = time.monotonic()
            return request
        except BaseException:
            self.previews.pop(order_id, None)
            raise

    def await_preview(self, request):
        try:
            if not request["event"].wait(max(0, request["deadline"] - time.monotonic())):
                logging.getLogger(__name__).warning(
                    "preview_timeout id=%s callbacks=%s missing=%s", request["order_id"],
                    len(request["rows"]), request.get("missing", "all"))
                raise TimeoutError("IBKR_PREVIEW_TIMEOUT")
            if (
                request["app"] is not self.app
                or self.connection_generation != request["generation"]
            ):
                raise ConnectionError("PREVIEW_GENERATION_LOST")
            if request["error"]:
                raise RuntimeError(request["error"])
            request["ready_time"] = time.monotonic()
            rows = list(request["rows"])
            if not request["full"]:
                rows = rows[-1:]
            return {"status": "VALIDATED", "rows": rows}
        finally:
            self.previews.pop(request["order_id"], None)

    @staticmethod
    def _contract_object(value: Any) -> Any:
        from ibapi.contract import Contract

        result = Contract()
        result.conId = value["con_id"]
        result.symbol, result.secType, result.currency = value["symbol"], "STK", "USD"
        result.exchange = value["exchange"]
        result.primaryExchange = value.get("primary_exchange", "")
        return result

    def _make_app(self) -> Any:
        from ibapi.client import EClient  # type: ignore[import-untyped]
        from ibapi.wrapper import EWrapper  # type: ignore[import-untyped]

        session = self

        class App(EWrapper, EClient):  # type: ignore[misc]
            def __init__(self) -> None:
                EClient.__init__(self, self)

            def nextValidId(self, orderId: Any) -> Any:
                if session.app is not self:
                    return
                session.next_id = max(session.next_id, orderId)
                session.ready.set()

            def managedAccounts(self, accountsList: Any) -> Any:
                if session.app is not self:
                    return
                session.accounts = [a for a in accountsList.split(",") if a]
                session.accounts_ready.set()

            def fail_handshake(self, reason):
                if not session.healthy and not session.handshake_error:
                    session.handshake_error = reason
                    session.ready.set()
                    session.accounts_ready.set()

            def connectionClosed(self) -> Any:
                if session.app is not self:
                    return
                self.fail_handshake("IBKR_HANDSHAKE_CLOSED")
                session.account_stream_valid = False
                session.healthy = False
                session._emit(
                    "connection",
                    {
                        "status": "DISCONNECTED",
                        "client_id": session.profile.client_id,
                        "generation": session.connection_generation,
                    },
                )

            def error(
                self,
                reqId: Any,
                errorTime: Any,
                errorCode: Any,
                errorString: Any,
                advancedOrderRejectJson: Any = "",
            ) -> Any:
                if session.app is not self:
                    return
                value = {
                    "request_id": reqId,
                    "code": errorCode,
                    "message": errorString,
                    "advanced_order_reject_json": advancedOrderRejectJson,
                    "connection_generation": session.connection_generation,
                }
                session.errors.append(value)
                del session.errors[:-100]
                if errorCode in {1100, 1101, 1102, 1300, 504, 326, 2100, 2101}:
                    session.account_stream_valid = False
                if errorCode == 326 and not session.healthy:
                    self.fail_handshake("IBKR_HANDSHAKE_CLIENT_IN_USE")
                    return
                if errorCode in {1100, 1300, 504, 326}:
                    session.healthy = False
                    session.connection_failures += 1
                    session.retry_after = (
                        time.monotonic() + DELAYS[min(session.connection_failures - 1, 4)]
                    )
                if errorCode == 1101:
                    # Market data was lost; old cached sides cannot survive this generation.
                    with session.quote_lock:
                        for key in list(session.quotes):
                            session._cancel_quote(key)
                if errorCode in INFO_CODES:
                    session.informational_counts[errorCode] = (
                        session.informational_counts.get(errorCode, 0) + 1
                    )
                    return
                if reqId in session.bidask_ids:
                    with session.quote_lock:
                        key = session.bidask_ids.pop(reqId, None)
                        session.bidask.pop(key, None)
                    return
                preview = session.previews.get(reqId)
                if errorCode == 2161:
                    # A warning is neither margin evidence nor rejection. Even
                    # an unchanged subsequent status can clear an initial hint.
                    if reqId in session.preview_ids:
                        return
                    if reqId in session.orders:
                        session.orders[reqId].pop("price_cap", None)
                if preview and errorCode not in {354, 10167}:
                    preview["error"] = f"IBKR_{errorCode}: {errorString}"
                    preview["event"].set()
                    return
                if reqId in session.preview_ids and errorCode in {201, 203, 321, 387, 10052}:
                    session.invalid_previews.add(reqId)
                    session._emit("preview_error", value)
                    return
                request = session.requests.get(reqId)
                if request:
                    request["error"] = f"IBKR_{errorCode}: {errorString}"
                    request['error_code'] = errorCode
                    request["event"].set()
                with session.quote_lock:
                    key = session.quote_ids.get(reqId)
                    if key:
                        if session.close_views:
                            session._before_change(key)
                        session.quotes[key]["error"] = f"IBKR_{errorCode}: {errorString}"
                order_rejection = errorCode in {201, 203, 321, 387, 10052}
                if (request or key) and not order_rejection:
                    return
                session._emit(
                    "error", {**value, "order_id": reqId, "client_id": session.profile.client_id}
                )
                if errorCode in {201, 203, 321, 387, 10052}:
                    session._emit(
                        "order",
                        {
                            "order_id": reqId,
                            "client_id": session.profile.client_id,
                            "status": "Rejected",
                            "synthetic": True,
                            "error": value,
                        },
                    )

            def contractDetails(self, reqId: Any, details: Any) -> Any:
                c = details.contract
                request = session.requests.get(reqId)
                if request:
                    request["rows"].append(
                        {
                            "con_id": c.conId,
                            "symbol": c.symbol,
                            "currency": c.currency,
                            "exchange": c.exchange,
                            "primary_exchange": c.primaryExchange,
                            "min_tick": str(details.minTick),
                            "valid_exchanges": details.validExchanges.split(","),
                            "market_rule_ids": details.marketRuleIds.split(","),
                            "trading_hours": details.tradingHours,
                            "liquid_hours": details.liquidHours,
                            "time_zone": details.timeZoneId,
                            "order_types": details.orderTypes,
                        }
                    )

            def contractDetailsEnd(self, reqId: Any) -> Any:
                if session.app is self and reqId in session.requests:
                    session.requests[reqId]["event"].set()

            def marketRule(self, marketRuleId: Any, priceIncrements: Any) -> Any:
                if session.app is self and marketRuleId in session.rule_requests:
                    request = session.rule_requests[marketRuleId]
                    request["rows"] = [
                        {"low_edge": str(p.lowEdge), "increment": str(p.increment)}
                        for p in priceIncrements
                    ]
                    request["event"].set()

            def marketDataType(self, reqId: Any, marketDataType: Any) -> Any:
                with session.quote_lock:
                    key = session.quote_ids.get(reqId)
                    if key:
                        if session.close_views:
                            session._before_change(key)
                        session.quotes[key]["market_data_type"] = marketDataType
                        session.note_tick(key, session.quotes[key])

            def tickGeneric(self, reqId, tickType, value):
                if tickType == 49 and value in {-1, 0, 1, 2}:
                    with session.quote_lock:
                        key = session.quote_ids.get(reqId)
                        if key:
                            if session.close_views:
                                session._before_change(key)
                            session.quotes[key]['halted'] = value
                            session.note_tick(key, session.quotes[key])

            def tickPrice(self, reqId: Any, tickType: Any, price: Any, attrib: Any) -> Any:
                with session.quote_lock:
                    key = session.quote_ids.get(reqId)
                    if key and tickType in {1, 2}:
                        if session.close_views:
                            session._before_change(key)
                        value = session.quotes[key]
                        field = "bid" if tickType == 1 else "ask"
                        value[field] = price
                        value[field + "_at"] = time.time()
                        value[field + "_pending"] = True
                        session.note_tick(key, value)

            def tickSize(self, reqId, tickType, size):
                with session.quote_lock:
                    key = session.quote_ids.get(reqId)
                    if key and tickType in {0, 3}:
                        if session.close_views:
                            session._before_change(key)
                        value = session.quotes[key]
                        field = "bid" if tickType == 0 else "ask"
                        value[field + "_size"] = str(size)
                        if field in value:
                            value[field + "_pending"] = False
                            value[field + "_received_mono"] = time.monotonic()
                            value[field + "_received_at"] = time.time()
                            session.note_tick(key, value)

            def tickByTickBidAsk(
                self, reqId, stamp, bidPrice, askPrice, bidSize, askSize, tickAttribBidAsk
            ):
                with session.quote_lock:
                    key = session.bidask_ids.get(reqId)
                    if session.app is not self or not key or key not in session.quotes:
                        return
                    tick = session.bidask[key]
                    now = time.time()
                    # IB tick timestamps are whole UTC seconds. A delayed batch
                    # cannot acquire freshness by arriving after a socket stall.
                    if (
                        not stamp
                        or stamp < tick.get("source_second", 0)
                        or stamp < int(now) - session.profile.strategy.quote_max_age_seconds
                    ):
                        return
                    # An opposite-side change alone must not uncover our retired price.
                    if tick.get("bid") != bidPrice or tick.get("bid_size") != str(bidSize):
                        tick["bid_received_at"] = now
                    if tick.get("ask") != askPrice or tick.get("ask_size") != str(askSize):
                        tick["ask_received_at"] = now
                    tick.update(
                        bid=bidPrice,
                        ask=askPrice,
                        bid_size=str(bidSize),
                        ask_size=str(askSize),
                        received_at=now,
                        source_second=stamp,
                        market_data_type=1,
                        source="BidAsk",
                    )
                    current = session.quotes[key]
                    if (
                        session.complete_tick(tick)
                        and current.get("market_data_type") in (None, 1)
                        and current.get("halted") not in (1, 2)
                    ):
                        session.note_tick(key, tick)

            def historicalData(self, reqId, bar):
                request = session.requests.get(reqId)
                if request:
                    request["rows"].append(
                        dict(date=bar.date, high=bar.high, low=bar.low, close=bar.close)
                    )

            def historicalDataEnd(self, reqId, start, end):
                request = session.requests.get(reqId)
                if request:
                    request["event"].set()

            def openOrder(
                self, orderId: Any, contract: Any, order: Any, orderState: Any, source="open"
            ) -> Any:
                if session.app is not self:
                    return
                if order.whatIf or orderId in session.preview_ids:
                    request = session.previews.get(orderId)
                    if not request or request["app"] is not self:
                        if orderId in session.preview_ids and (
                            getattr(orderState, "rejectReason", "")
                            or orderState.status in {"Rejected", "Inactive"}
                        ):
                            session.invalid_previews.add(orderId)
                        return
                    request.setdefault("callback_time", time.monotonic())
                    trace = request.get("_trace")
                    if trace is not None:
                        with trace.span("execution.what_if.callback.enter", order_id=orderId):
                            pass
                    request["rows"].append(
                        {
                            "status": orderState.status,
                            **{
                                field + "_" + suffix.lower(): getattr(
                                    orderState, attr + suffix, None
                                )
                                for field, attr in (
                                    ("initial_margin", "initMargin"),
                                    ("maintenance_margin", "maintMargin"),
                                    ("equity_with_loan", "equityWithLoan"),
                                )
                                for suffix in ("Before", "After", "Change")
                            },
                            "initial_margin_change": orderState.initMarginChange,
                            "maintenance_margin_change": orderState.maintMarginChange,
                            "warning": orderState.warningText,
                            "reject_reason": getattr(orderState, "rejectReason", ""),
                        }
                    )
                    from .risk_budget import FIELDS, merge_preview, margin_number

                    try:
                        latest = request["rows"][-1]
                        ready = (
                            merge_preview(request["rows"])
                            if request["full"]
                            else margin_number(latest["initial_margin_change"]) is not None
                        )
                        if request["full"]:
                            if margin_number(latest["initial_margin_change"]) is not None:
                                request.setdefault("initial_time", time.monotonic())
                            if ready:
                                request["complete_time"] = time.monotonic()
                            else:
                                request["missing"] = [
                                    k for k in FIELDS if not any(
                                        margin_number(row.get(k + "_change")) is not None
                                        or all(margin_number(row.get(k + part)) is not None
                                               for part in ("_before", "_after"))
                                        for row in request["rows"]
                                    )
                                ]
                        if not ready and not latest["reject_reason"]:
                            return
                    except ValueError as exc:
                        request["error"] = str(exc)
                    request["event"].set()
                    if trace is not None:
                        with trace.span("execution.what_if.callback.set", order_id=orderId):
                            pass
                    return
                if order.account != session.profile.expected_account_id:
                    return
                if source == "open" and not session.open_event.is_set() and hasattr(session, "_open_witness"):
                    session._open_witness.add((order.permId, order.clientId, orderId))
                value = {
                    "order_id": orderId,
                    "source": source,
                    "connection_generation": session.connection_generation,
                    "snapshot_started": session.open_started,
                    "received_at": time.time(),
                    "side": order.action,
                    "total": str(order.totalQuantity),
                    "order_type": order.orderType,
                    "price": str(order.lmtPrice),
                    "con_id": contract.conId,
                    "order_ref": order.orderRef,
                    "client_id": order.clientId,
                    "perm_id": order.permId,
                    "status": orderState.status,
                    "exchange": contract.exchange,
                    "tif": order.tif,
                    "outside_rth": order.outsideRth,
                    "include_early": getattr(order, "includeEarly", False),
                }
                if source == "completed":
                    from .risk_budget import margin_number

                    filled = margin_number(getattr(order, "filledQuantity", None))
                    if filled is not None:
                        value["filled"] = str(filled)
                last = session.orders.get(orderId, {})
                if (
                    source == "open"
                    and not value["snapshot_started"]
                    and all(last.get(k) == v for k, v in value.items() if k != "received_at")
                ):
                    return
                session.next_id = max(session.next_id, orderId + 1)
                session._emit("order", value)
                session.orders[orderId] = value

            def orderStatus(
                self,
                orderId: Any,
                status: Any,
                filled: Any,
                remaining: Any,
                avgFillPrice: Any,
                permId: Any,
                parentId: Any,
                lastFillPrice: Any,
                clientId: Any,
                whyHeld: Any,
                mktCapPrice: Any,
            ) -> Any:
                if session.app is not self or orderId in session.preview_ids:
                    return
                value = {
                    "order_id": orderId,
                    "client_id": clientId,
                    "status": status,
                    "source": "status",
                    "received_at": time.time(),
                    "connection_generation": session.connection_generation,
                    "why_held": whyHeld,
                    "price_cap": mktCapPrice if mktCapPrice and 0 < mktCapPrice < 1e300 else 0,
                    "filled": str(filled),
                    "remaining": str(remaining),
                    "perm_id": permId,
                }
                last = session.orders.get(orderId, {})
                if all(last.get(k) == v for k, v in value.items() if k != "received_at"):
                    return
                session._emit("order", value)
                session.orders[orderId] = {**last, **value}

            def openOrderEnd(self) -> Any:
                if session.app is self:
                    session.open_started = 0
                    session.open_event.set()

            def completedOrder(self, contract: Any, order: Any, orderState: Any) -> Any:
                self.openOrder(order.orderId, contract, order, orderState, "completed")

            def completedOrdersEnd(self) -> Any:
                if session.app is self:
                    session.completed_event.set()

            def execDetails(self, reqId: Any, contract: Any, execution: Any) -> Any:
                if session.app is not self:
                    return
                if execution.acctNumber != session.profile.expected_account_id:
                    return
                witness = session.requests.get(reqId, {}).get("execution_witness")
                if witness is not None:
                    witness[execution.execId] = (execution.permId, contract.conId,
                        "BUY" if execution.side == "BOT" else "SELL", str(execution.shares), str(execution.price))
                session._report(
                    "fill",
                    {
                        "account": execution.acctNumber,
                        "exec_id": execution.execId,
                        "client_id": execution.clientId,
                        "order_id": execution.orderId,
                        "order_ref": execution.orderRef,
                        "perm_id": execution.permId,
                        "con_id": contract.conId,
                        "quantity": str(execution.shares),
                        "cum_qty": str(execution.cumQty),
                        "price": str(execution.price),
                        "side": "BUY" if execution.side == "BOT" else "SELL",
                        "time": execution_time(execution.time),
                        "precision_s": 1,
                    },
                )

            def execDetailsEnd(self, reqId: Any) -> Any:
                if reqId in session.requests:
                    session.requests[reqId]["event"].set()

            def commissionAndFeesReport(self, report: Any) -> Any:
                if session.app is not self:
                    return
                session._report(
                    "fees",
                    {
                        "exec_id": report.execId,
                        "commission": str(report.commissionAndFees),
                        "currency": report.currency,
                        "realized_pnl": str(report.realizedPNL),
                    },
                )

            def position(self, account: Any, contract: Any, pos: Any, avgCost: Any) -> Any:
                if session.app is self and account == session.profile.expected_account_id:
                    cid = contract.conId
                    old = session.positions.get(cid)
                    session.positions[cid] = str(pos)
                    if old != str(pos) and session.account_stream_valid:
                        for wake in tuple(session.position_wakes.get(cid, {}).values()):
                            wake()

            def positionEnd(self) -> Any:
                if session.app is self:
                    session.position_event.set()

            def accountSummary(self, reqId, account, tag, value, currency):
                request = session.requests.get(reqId)
                if request:
                    request["rows"].append(
                        dict(account=account, tag=tag, value=value, currency=currency)
                    )

            def accountSummaryEnd(self, reqId):
                request = session.requests.get(reqId)
                if request:
                    request["event"].set()

            def updateAccountValue(
                self, key: Any, value: Any, currency: Any, accountName: Any
            ) -> Any:
                if session.app is not self or accountName != session.profile.expected_account_id:
                    return
                values = session.account_loading if session.account_loading is not None else session.account_values
                if str(key).lower() == "accountready":
                    values["AccountReady"] = value
                    if str(value).lower() not in {"true", "1"}:
                        session.account_stream_valid = False
                elif key in {
                    "NetLiquidation",
                    "AvailableFunds",
                    "LookAheadAvailableFunds",
                    "SettledCash",
                    "EquityWithLoanValue",
                    "InitMarginReq",
                    "MaintMarginReq",
                    "ExcessLiquidity",
                    "LookAheadExcessLiquidity",
                    "LookAheadInitMarginReq",
                    "LookAheadMaintMarginReq",
                }:
                    values[key] = {"value": value, "currency": currency, "asof": time.time()}

            def updatePortfolio(
                self,
                contract: Any,
                position: Any,
                marketPrice: Any,
                marketValue: Any,
                averageCost: Any,
                unrealizedPNL: Any,
                realizedPNL: Any,
                accountName: Any,
            ) -> Any:
                if session.app is not self or accountName != session.profile.expected_account_id:
                    return
                session.portfolio[contract.conId] = {
                    "con_id": contract.conId,
                    "symbol": contract.symbol,
                    "security_type": contract.secType,
                    "currency": contract.currency,
                    "quantity": str(position),
                    "market_value": str(marketValue),
                    "market_price": str(marketPrice),
                }

            def updateAccountTime(self, timeStamp):
                if session.app is not self:
                    return
                if timeStamp != session.account_time and session.account_stream_valid:
                    session.account_checked = time.monotonic()
                if timeStamp != session.account_time:
                    logging.getLogger(__name__).info("account_time_update generation=%s timestamp=%s", session.connection_generation, timeStamp)
                session.account_time = timeStamp

            def accountDownloadEnd(self, accountName: Any) -> Any:
                if session.app is not self:
                    return
                if accountName == session.profile.expected_account_id:
                    if session.account_loading is not None:
                        session.account_values = session.account_loading
                        session.account_loading = None
                        session.account_stream_valid = session.healthy and str(session.account_values.get("AccountReady","")).lower() in {"true","1"}
                    session.account_event.set()

        def guarded(method):
            def callback(app, *args):
                with session.account_lock:
                    if session.app is app:
                        return method(app, *args)
            return callback
        for name in ("position", "positionEnd", "updateAccountValue", "updatePortfolio", "accountDownloadEnd", "updateAccountTime"):
            setattr(App, name, guarded(getattr(App, name)))
        return App()
