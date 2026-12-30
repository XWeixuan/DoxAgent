"""Read-only socket generations; order writer identity and recovery stay unchanged."""

import itertools
import logging
import secrets
import threading
import time
from functools import wraps

from .ibkr_session import IbkrSession
from .schema import account_fuse

# Disjoint from configured small writer IDs. Never reuse an ID in this process;
# random starting point also separates overlapping processes during releases.
_CLIENT_IDS = itertools.count(1_000_000_000 + secrets.randbelow(500_000_000))
_RETRY_SECONDS = (1, 2, 5, 10)
PERSISTENT_QUOTE_ERRORS = {200, 354, 10089, 10186, 10197}


class MarketDataUnavailable(RuntimeError):
    def __init__(self, reason, *, code=None, scope="connection", **details):
        self.diagnostic = dict(reason=reason, scope=scope, **details)
        if code is not None:
            self.diagnostic["ib_code"] = code
        super().__init__(reason + (f": IBKR_{code}" if code is not None else ""))


class ReadOnlyDataSession(IbkrSession):
    read_only = True

    def __init__(self, profile):
        super().__init__(profile)
        self.connect_lock = threading.RLock()
        self.callback_lock = threading.RLock()
        self.handshake = threading.Event()
        self.loss_epoch = 0
        self.socket_ready = False
        self.backend_up = True
        self.closed = False
        self.failure = None
        self.client_id = None
        self.subscriptions = {}
        self.rejections = {}
        self.waiters = {}
        self.restore_pending = False
        self._last_status = None

    def _status(self, reason, code=None):
        if reason != "CONNECTED":
            with self.quote_lock:
                for condition in self.waiters.values():
                    condition.notify_all()
        self.failure = None if reason == "CONNECTED" else MarketDataUnavailable(reason, code=code)
        state = (reason, code, self.client_id)
        if self._last_status != state:
            self._last_status = state
            logging.getLogger(__name__).info(
                "market_data_connection status=%s ib_code=%s client_id=%s generation=%s",
                reason,
                code,
                self.client_id,
                self.connection_generation,
            )

    def diagnostic(self):
        value = self.failure.diagnostic if self.failure else {"reason": "QUOTE_MISSING"}
        return {**value, "client_id": self.client_id, "generation": self.connection_generation}

    def _fail_requests(self, reason):
        for request in list(self.requests.values()):
            request["error"] = reason
            request["event"].set()

    def _detach(self):
        # Fence before disconnect: EClient.disconnect can invoke connectionClosed.
        with self.callback_lock:
            old, self.app = self.app, None
            self.healthy = self.socket_ready = False
            self._fail_requests("MARKET_DATA_SOCKET_LOST")
            with self.quote_lock:
                self.quotes.clear()
                self.quote_ids.clear()
                self.bidask.clear()
                self.bidask_ids.clear()
                for condition in self.waiters.values():
                    condition.notify_all()
        if old:
            old.disconnect()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
            if not self.thread.is_alive():
                self.thread = None

    def connect(self):
        with self.connect_lock:
            if self.closed:
                raise MarketDataUnavailable("MARKET_DATA_CLOSED")
            if self.app and self.app.isConnected() and self.socket_ready:
                if not self.backend_up:
                    raise self.failure or MarketDataUnavailable("MARKET_DATA_BACKEND_DOWN")
                self._restore()
                return
            if time.monotonic() < self.retry_after:
                raise self.failure or MarketDataUnavailable("MARKET_DATA_RECONNECT_WAIT")
            self._detach()
            try:
                if self.thread and self.thread.is_alive():
                    raise MarketDataUnavailable("MARKET_DATA_PREVIOUS_SOCKET_RUNNING")
                self.ready.clear()
                self.accounts_ready.clear()
                self.handshake.clear()
                self.accounts = []
                self.backend_up = True
                self.failure = None
                self.client_id = next(_CLIENT_IDS)
                self.connection_generation += 1
                with self.callback_lock:
                    self.app = self._make_app()
                self.app.connect(self.profile.host, self.profile.port, self.client_id)
                self.thread = threading.Thread(
                    target=self.app.run, daemon=True, name="doxagent-quotes"
                )
                self.thread.start()
                if not self.handshake.wait(self.profile.strategy.request_timeout_seconds):
                    raise MarketDataUnavailable("MARKET_DATA_HANDSHAKE_TIMEOUT")
                if not self.ready.is_set() or not self.accounts_ready.is_set():
                    raise self.failure or MarketDataUnavailable("MARKET_DATA_HANDSHAKE_FAILED")
                account_fuse(self.profile, self.accounts)
                self.socket_ready = True
                if not self.backend_up:
                    raise self.failure or MarketDataUnavailable("MARKET_DATA_BACKEND_DOWN")
                self.healthy = True
                self.connection_failures = 0
                self.retry_after = 0
                self.restore_pending = True
                self._restore()
                self._status("CONNECTED")
            except Exception as exc:
                # An established socket with an IB backend outage is kept alive.
                if not self.socket_ready:
                    self._detach()
                    self.connection_failures += 1
                    self.retry_after = (
                        time.monotonic()
                        + _RETRY_SECONDS[min(self.connection_failures - 1, len(_RETRY_SECONDS) - 1)]
                    )
                fault = (
                    exc
                    if isinstance(exc, MarketDataUnavailable)
                    else MarketDataUnavailable("MARKET_DATA_HANDSHAKE_FAILED", detail=str(exc))
                )
                self._status(fault.diagnostic["reason"], fault.diagnostic.get("ib_code"))
                self.failure = fault
                if fault is exc:
                    raise
                raise fault from exc

    def maintain(self):
        try:
            self.connect()
        except MarketDataUnavailable:
            pass  # Session owns bounded retry timing; no account-wide cooldown.

    def _restore(self):
        with self.callback_lock, self.quote_lock:
            if not self.restore_pending:
                return
            for key, contract in list(self.subscriptions.items()):
                owners = self.quote_owners.get(key, set())
                # Resident-only streams come back incrementally on the maintenance lane.
                if owners and owners != {"resident"}:
                    self._cancel_quote(key)
                    super()._subscribe_quote(contract, next(iter(owners)))
                    self.quotes[key]["subscribed_mono"] = time.monotonic()
            self.restore_pending = False

    def subscribe_quote(self, contract, owner, *, refresh=False, refresh_if=None):
        with self.connect_lock:
            self.connect()
            with self.callback_lock:
                if not self.healthy:
                    raise self.failure or MarketDataUnavailable("MARKET_DATA_SOCKET_LOST")
                key = (contract["con_id"], contract["exchange"])
                rejected = self.rejections.get(key)
                if rejected:
                    if time.monotonic() < rejected["until"]:
                        raise MarketDataUnavailable(
                            "QUOTE_REQUEST_REJECTED", scope="contract", code=rejected["code"]
                        )
                    self.rejections.pop(key, None)
                self.subscriptions[key] = dict(contract)
                with self.quote_lock:
                    now = time.monotonic()
                    if (refresh and now >= self.quote_refresh_after.get(key, 0)
                            and (refresh_if is None or refresh_if(self.quotes.get(key) or {}))):
                        self._cancel_quote(key, keep_bidask=True)
                        self.quote_refresh_after[key] = now + max(
                            1, self.profile.strategy.request_timeout_seconds
                        )
                    super()._subscribe_quote(contract, owner)
                    self.quotes[key].setdefault("subscribed_mono", now)

    def wait_quote(self, contract, side, age, both, timeout):
        from .strategy import valid_quote_side

        key = (contract["con_id"], contract["exchange"])
        sides = ("BUY", "SELL") if both else (side,)
        with self.quote_lock:
            condition = self.waiters.setdefault(key, threading.Condition(self.quote_lock))

            def ready():
                value = dict(self.quotes.get(key) or {}, _continuous=True)
                return (not self.healthy or not value or value.get("error")
                        or all(valid_quote_side(value, s, age) for s in sides))

            try:
                return condition.wait_for(ready, timeout)
            finally:
                # Conditions are only retained while a subscription exists.
                if key not in self.quote_owners:
                    self.waiters.pop(key, None)

    def release_quote(self, contract, owner):
        with self.callback_lock:
            key = (contract["con_id"], contract["exchange"])
            with self.quote_lock:
                value = self.quotes.get(key, {})
                if value.get("error_code") in PERSISTENT_QUOTE_ERRORS:
                    self.rejections[key] = dict(
                        code=value["error_code"],
                        until=value.get("error_mono", time.monotonic()) + 10,
                    )
                    while len(self.rejections) > 128:
                        self.rejections.pop(next(iter(self.rejections)))
            super().release_quote(contract, owner)
            if key not in self.quote_owners:
                self.subscriptions.pop(key, None)
                with self.quote_lock:
                    if condition := self.waiters.pop(key, None):
                        condition.notify_all()

    def close(self):
        with self.connect_lock:
            self.closed = True
            self._detach()
            with self.callback_lock, self.quote_lock:
                self.quote_owners.clear()
                self.subscriptions.clear()
                self.quote_refresh_after.clear()
                self.rejections.clear()

    def _connection_error(self, req_id, code):
        if code in {1100, 1101, 1102, 502, 504, 326, 1300}:
            self.errors.append(
                dict(request_id=req_id, code=code, connection_generation=self.connection_generation)
            )
            del self.errors[:-100]
        if code == 1100:
            self.backend_up = self.healthy = False
            self._fail_requests("MARKET_DATA_BACKEND_DOWN: IBKR_1100")
            with self.quote_lock:
                for key, tick in list(self.bidask.items()):
                    self.bidask[key] = dict(request_id=tick["request_id"], generation=tick["generation"])
                for key, value in list(self.quotes.items()):
                    self.quotes[key] = {
                        k: value[k]
                        for k in ("request_id", "market_data_type", "generation", "venue")
                        if k in value
                    }
            self._status("MARKET_DATA_BACKEND_DOWN", code)
        elif code in {1101, 1102}:
            self.backend_up = True
            self.healthy = self.socket_ready
            if code == 1101:
                self.loss_epoch += 1
                self.restore_pending = True
                # Remove lost reqIds immediately; late ticks cannot populate new books.
                with self.quote_lock:
                    self.quotes.clear()
                    self.quote_ids.clear()
                    self.bidask.clear()
                    self.bidask_ids.clear()
            else:
                with self.quote_lock:
                    for value in self.quotes.values():
                        value["subscribed_mono"] = time.monotonic()
            self._status("CONNECTED" if self.socket_ready else "CONNECTING", code)
        elif code in {502, 504, 326, 1300}:
            self.healthy = self.socket_ready = False
            self._status(
                "MARKET_DATA_HANDSHAKE_FAILED"
                if not self.ready.is_set()
                else "MARKET_DATA_SOCKET_LOST",
                code,
            )
            self._fail_requests(str(self.failure))
            self.handshake.set()
        else:
            return False
        return True

    def _make_app(self):
        app = super()._make_app()

        # Fence every callback owned by the adapter, including contract/history
        # replies. Methods inherited from EClient (requests, run, disconnect) stay intact.
        def guarded(name, callback):
            @wraps(callback)
            def invoke(*args, **kwargs):
                with self.callback_lock:
                    if self.app is not app:
                        return
                    if (
                        name in {"tickPrice", "tickSize", "tickByTickBidAsk"}
                        and not self.backend_up
                    ):
                        return
                    if name == "connectionClosed":
                        self.healthy = self.socket_ready = False
                        self._status("MARKET_DATA_SOCKET_LOST")
                        self._fail_requests("MARKET_DATA_SOCKET_LOST")
                        self.handshake.set()
                        return
                    if name == "error":
                        req_id = kwargs.get("reqId", args[0] if args else -1)
                        code = kwargs.get("errorCode", args[2] if len(args) > 2 else None)
                        if self._connection_error(req_id, code):
                            return
                        key = self.quote_ids.get(req_id)
                        if key and code not in {2100, 2104, 2106, 2107, 2108, 2158, 2186}:
                            self.quotes[key]["error_code"] = code
                            self.quotes[key]["error_mono"] = time.monotonic()
                    result = callback(*args, **kwargs)
                    if self.waiters and name in {"tickSize", "marketDataType", "error"}:
                        req = kwargs.get("reqId", args[0] if args else -1)
                        with self.quote_lock:
                            if condition := self.waiters.get(self.quote_ids.get(req)):
                                condition.notify_all()
                    if name in {"nextValidId", "managedAccounts"}:
                        if self.ready.is_set() and self.accounts_ready.is_set():
                            self.handshake.set()
                    return result

            return invoke

        for name, method in type(app).__dict__.items():
            if not name.startswith("_") and callable(method):
                setattr(app, name, guarded(name, getattr(app, name)))
        return app
