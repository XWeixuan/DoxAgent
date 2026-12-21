"""Long-lived IBKR news session with streaming tick 292 and historical fallback."""

from __future__ import annotations

import asyncio
import re
import threading
import time
import functools
import sys
from concurrent.futures import ThreadPoolExecutor
from collections import OrderedDict, defaultdict
from contextvars import ContextVar, copy_context
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from html import unescape
from typing import Any, Protocol, cast

from doxagent.message_bus_v2.schema import (
    JsonObject,
    PollContext,
    PollResult,
    RawMessageInput,
    utc_now,
)
from doxagent.settings import DoxAgentSettings

from .collection_override import REQUEST_GATE, CollectionStopped

_NEWS_SEND=ContextVar('ibkr_news_send',default=None)
_NEWS_BODY_TRACE=ContextVar('ibkr_news_body_trace',default=None)


class NewsRequestError(RuntimeError):
    """One request failed; the shared socket may still be healthy."""


class NewsRequestTimeout(NewsRequestError):
    pass


def _observe_connection_send(connection):
    """Observe framed socket bytes, independent of SDK/protobuf message APIs."""
    send_gate = threading.Lock()
    next_send = 0.0
    def send(packet):
        nonlocal next_send
        # This lock owns only the news socket's send clock. Never sleep with
        # the connection lock held; the reader and callbacks remain runnable.
        with send_gate:
            delay=next_send-time.perf_counter()
            if delay>0:
                time.sleep(delay)
            with connection.lock:
                if not connection.isConnected():
                    raise ConnectionError('ibkr_news_disconnected')
                started = utc_now().isoformat()
                sent = connection.socket.send(packet)
            next_send=time.perf_counter()+.1
        if sent != len(packet):
            raise ConnectionError('ibkr_news_incomplete_socket_write')
        trace = _NEWS_SEND.get()
        if trace is not None:
            trace.update(request_started_at=started, proof_basis='TRANSPORT_SEND',sdk_send_wait_ms=round(max(0,delay)*1000))
        return sent
    connection.sendMsg = send


def _row_version(row):
    stamp=_published(row.get('time'))
    return (stamp.isoformat() if stamp else str(row.get('time','')),str(row.get('headline','')))


class IbkrNewsGatewayProtocol(Protocol):
    def poll(
        self, ticker: str, since: datetime, until: datetime
    ) -> tuple[list[JsonObject], JsonObject]: ...
    def close(self) -> None: ...


class IbkrNewsGateway:
    """One TWS socket connection shared by every ticker binding in the worker."""

    def __init__(self, settings: DoxAgentSettings) -> None:
        self.settings = settings
        self._app: Any | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.RLock()
        self._routing_lock = threading.RLock()
        self._id_lock = threading.Lock()
        self._stream_lock = threading.Lock()
        self._subscriptions: dict[str, int] = {}
        self._conids: dict[str, int] = {}
        self._stream: dict[str, list[JsonObject]] = defaultdict(list)
        self._next_request_id = 29_200
        self.on_news = None
        self._data_source = None
        self._articles = OrderedDict()
        self._delivered = defaultdict(dict)
        self._delivered_versions = defaultdict(dict)
        self._tick_versions = OrderedDict()

    def _receive_tick(self, ticker, row):
        key=(str(row['providerCode']),str(row['articleId']))
        tick_key=(ticker,*key)
        version=_row_version(row)
        with self._stream_lock:
            if self._tick_versions.get(tick_key)==version:
                return False
            self._tick_versions[tick_key]=version
            self._tick_versions.move_to_end(tick_key)
            while len(self._tick_versions)>4096:
                self._tick_versions.popitem(last=False)
            self._delivered[ticker].pop(':'.join(key),None)
            self._stream[ticker].append(row)
        if self.on_news is not None:
            self.on_news(ticker)
        return True

    def _request_id(self) -> int:
        with self._id_lock:
            self._next_request_id += 1
            return self._next_request_id

    def _ensure(self) -> Any:
        if not self.settings.ibkr_tws_enabled:
            raise RuntimeError("IBKR_TWS_ENABLED must be true for IBKR news")
        if self._app is not None and self._app.isConnected():
            return self._app
        if self._app is not None:
            self._app.disconnect()
            self._app = None
            self._subscriptions.clear()
            self._conids.clear()
        try:
            from ibapi.client import EClient  # type: ignore[import-untyped]
            from ibapi.wrapper import EWrapper  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError("ibapi is required for IBKR news") from exc
        owner = self

        class App(EWrapper, EClient):  # type: ignore[misc]
            def __init__(self) -> None:
                EWrapper.__init__(self)
                EClient.__init__(self, self)
                self.connected = threading.Event()
                self.providers_done = threading.Event()
                self.contract_events: dict[int, threading.Event] = {}
                self.contract_results: dict[int, int] = {}
                self.historical_events: dict[int, threading.Event] = {}
                self.historical_rows: dict[int, list[JsonObject]] = defaultdict(list)
                self.article_events: dict[int, threading.Event] = {}
                self.article_results: dict[int, tuple[int, str]] = {}
                self.providers: list[tuple[str, str]] = []
                self.errors: list[str] = []

            def nextValidId(self, orderId: int) -> None:  # noqa: N802
                self.connected.set()

            def newsProviders(self, providers: list[Any]) -> None:  # noqa: N802
                self.providers = [(str(item.code), str(item.name)) for item in providers]
                self.providers_done.set()

            def contractDetails(self, reqId: int, details: Any) -> None:  # noqa: N802
                self.contract_results[reqId] = int(details.contract.conId)

            def contractDetailsEnd(self, reqId: int) -> None:  # noqa: N802
                self.contract_events.setdefault(reqId, threading.Event()).set()

            def tickNews(
                self,
                tickerId: int,
                timeStamp: int,
                providerCode: str,
                articleId: str,
                headline: str,
                extraData: str,
            ) -> None:  # noqa: N802,E501
                ticker = next(
                    (key for key, value in owner._subscriptions.items() if value == tickerId), ""
                )
                if ticker:
                    owner._receive_tick(ticker, {
                                "time": timeStamp,
                                "providerCode": providerCode,
                                "articleId": articleId,
                                "headline": headline,
                                "extraData": extraData,
                                "transport": "tick_292",
                                "callback_at": datetime.now(UTC).isoformat(),
                            })

            def historicalNews(
                self,
                requestId: int,
                timeValue: str,
                providerCode: str,
                articleId: str,
                headline: str,
            ) -> None:  # noqa: N802,E501
                rows = self.historical_rows.get(requestId)
                if rows is None:
                    return
                rows.append(
                    {
                        "time": timeValue,
                        "providerCode": providerCode,
                        "articleId": articleId,
                        "headline": headline,
                        "transport": "historical_fallback",
                        "callback_at": datetime.now(UTC).isoformat(),
                    }
                )

            def historicalNewsEnd(self, requestId: int, hasMore: bool) -> None:  # noqa: N802
                rows = self.historical_rows.get(requestId)
                event = self.historical_events.get(requestId)
                if rows is not None and event is not None:
                    rows.append({"_hasMore": bool(hasMore)})
                    event.set()

            def newsArticle(self, requestId: int, articleType: int, articleText: str) -> None:  # noqa: N802
                with owner._stream_lock:
                    event = self.article_events.get(requestId)
                    if event is not None:
                        self.article_results[requestId] = (articleType, articleText)
                        event.set()

            def error(self, reqId: int, *args: Any) -> None:
                error_code, error_string = _parse_error_args(args)
                if error_code is None:
                    return
                if error_code not in {2104, 2106, 2107, 2108, 2158}:
                    self.errors.append(f"{reqId}:{error_code}:{error_string}")
                for events in (self.contract_events, self.historical_events, self.article_events):
                    event = events.get(reqId)
                    if event is not None and error_code not in {2104, 2106, 2107, 2108, 2158}:
                        event.set()

        app = App()
        app.connect(
            self.settings.ibkr_tws_host,
            self.settings.ibkr_tws_port,
            clientId=self.settings.ibkr_news_client_id,
        )
        if not app.isConnected():
            app.disconnect()
            raise ConnectionError("IBKR news socket not connected")
        _observe_connection_send(app.conn)
        thread = threading.Thread(target=app.run, name="ibkr-news", daemon=True)
        thread.start()
        if not app.connected.wait(self.settings.ibkr_tws_timeout_seconds):
            app.disconnect()
            raise RuntimeError("IBKR news connection timed out")
        app.reqNewsProviders()
        if not app.providers_done.wait(self.settings.ibkr_tws_timeout_seconds):
            app.disconnect()
            raise RuntimeError("IBKR news provider discovery timed out")
        self._app, self._thread = app, thread
        return app

    def _conid(self, app: Any, ticker: str) -> int:
        if ticker in self._conids:
            return self._conids[ticker]
        from ibapi.contract import Contract  # type: ignore[import-untyped]

        request_id = self._request_id()
        event = app.contract_events.setdefault(request_id, threading.Event())
        contract = Contract()
        contract.symbol, contract.secType, contract.exchange, contract.currency = (
            ticker,
            "STK",
            "SMART",
            "USD",
        )
        try:
            app.reqContractDetails(request_id, contract)
            if not event.wait(self.settings.ibkr_tws_timeout_seconds):
                raise NewsRequestTimeout(f"IBKR contract lookup timed out for {ticker}")
            conid = app.contract_results.get(request_id)
        finally:
            app.contract_events.pop(request_id, None)
            app.contract_results.pop(request_id, None)
        if conid is None:
            raise NewsRequestError(f"IBKR contract not found for {ticker}")
        self._conids[ticker] = conid
        return int(conid)

    def _subscribe(self, app: Any, ticker: str) -> bool:
        if ticker in self._subscriptions:
            return False
        from ibapi.contract import Contract

        request_id = self._request_id()
        contract = Contract()
        if ticker == "__broadtape__":
            contract.conId, contract.symbol, contract.secType = 86710292, "DJ:N_PRL", "NEWS"
            contract.exchange = "DJ"
            generic = "mdoff,292"
        else:
            conid = self._conid(app, ticker)
            contract.conId, contract.symbol, contract.secType = conid, ticker, "STK"
            contract.exchange, contract.currency = "SMART", "USD"
            codes = "+".join(code for code, _ in app.providers)
            generic = "mdoff,292" + (f":{codes}" if codes else "")
        self._subscriptions[ticker] = request_id
        app.reqMktData(request_id, contract, generic, False, False, [])
        return True

    def _article(self, app: Any, provider: str, article_id: str, version=None) -> tuple[int | None, str | None]:
        cache_key=(provider,article_id,version)
        body_trace=_NEWS_BODY_TRACE.get()
        with self._stream_lock:
            cached = self._articles.get(cache_key)
        if cached and datetime.now(UTC) - cached[0] < timedelta(seconds=60):
            if body_trace is not None:
                body_trace.update(cache_reused=True,available_at=cached[0].isoformat())
            return cached[1]
        request_id = self._request_id()
        event = app.article_events.setdefault(request_id, threading.Event())
        try:
            token=_NEWS_SEND.set(body_trace)
            try:
                app.reqNewsArticle(request_id, provider, article_id, [])
            finally:
                _NEWS_SEND.reset(token)
            if not event.wait(min(self.settings.ibkr_tws_timeout_seconds, 5)):
                if body_trace is not None:body_trace['error']='sdk_article_timeout'
                return None, None
            result = cast(tuple[int | None, str | None], app.article_results.get(request_id, (None, None)))
            if body_trace is not None:
                body_trace.update(result_at=utc_now().isoformat(),cache_reused=False)
        finally:
            with self._stream_lock:
                app.article_events.pop(request_id, None)
                app.article_results.pop(request_id, None)
        if result[0] == 0 and result[1]:
            with self._stream_lock:
                self._articles[cache_key] = (datetime.now(UTC), result)
                while len(self._articles) > 512:
                    self._articles.popitem(last=False)
        return result

    def connect(self):
        """Reuse this gateway's routed news socket, including for BroadTape."""
        from doxagent.ibkr_data_sources import router

        def connect(source):
            with self._lock:
                endpoint = (source["host"], int(source["port"]))
                if self._data_source != endpoint:
                    self.close()
                    self.settings = self.settings.model_copy(
                        update=dict(ibkr_tws_host=endpoint[0], ibkr_tws_port=endpoint[1])
                    )
                    self._data_source = endpoint
                self._ensure()
                return source['name']

        # Choose/connect once before allowing concurrent ticker requests. Queued
        # callers must see the updated sticky selection/cooldown, rather than
        # repeatedly reconnecting the unavailable PAPER endpoint or closing a
        # LIVE socket another ticker is using.
        with self._routing_lock:
            name = router(self.settings).run('news', connect)
        return name

    def poll(self, ticker, since, until):
        name = self.connect()
        rows, metadata = self._poll(ticker, since, until)
        metadata['data_source'] = name
        return rows, metadata

    def _poll(
        self, ticker: str, since: datetime, until: datetime
    ) -> tuple[list[JsonObject], JsonObject]:
        with self._lock:
            app = self._ensure()
        self._subscribe(app, ticker)
        transport = "tick_292"
        has_more = False
        error_start = len(app.errors)
        # Periodic SDK reconciliation also recovers callback loss after restart.
        request_id = self._request_id()
        providers = "+".join(code for code, _ in app.providers)
        if not providers:
            raise RuntimeError("IBKR returned no subscribed news providers")
        from .poll_trace import request_started

        conid=self._conid(app,ticker)
        event = app.historical_events.setdefault(request_id, threading.Event())
        app.historical_rows[request_id] = []
        trace = request_started("SDK", f"ibkr://news/{ticker}", "ibkr_sdk")
        if trace is not None:
            trace["sdk_request_id"] = request_id
        try:
            token=_NEWS_SEND.set(trace)
            try:
                # Current IB news accepts the documented dashed date format.
                # Supplying both dates makes the server ignore endDateTime;
                # request the latest bounded page and retain the local cutoff.
                app.reqHistoricalNews(request_id,conid,providers,"",
                    until.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S"),300,[])
            finally:
                _NEWS_SEND.reset(token)
            if not event.wait(self.settings.ibkr_tws_timeout_seconds):
                raise NewsRequestTimeout("IBKR historical news request timed out")
        finally:
            app.historical_events.pop(request_id, None)
            raw = app.historical_rows.pop(request_id, [])
            # Even an interrupted response may contain useful news. Keep it in
            # the existing stream until durable capture acknowledges the rows.
            with self._stream_lock:
                self._stream[ticker].extend(item for item in raw if "articleId" in item)
        if trace is not None:
            trace["response_received_at"] = datetime.now(UTC).isoformat()
            trace["status"] = "CALLBACK_COMPLETE"
            trace["sdk_callback_ms"]=round((datetime.fromisoformat(trace["response_received_at"])-datetime.fromisoformat(trace["request_started_at"])).total_seconds()*1000)
        if not any('_hasMore' in item for item in raw):
            if trace is not None:
                trace['status'] = 'SDK_ERROR'
            raise NewsRequestError('IBKR historical news did not reach historicalNewsEnd')
        has_more = any(bool(item.get("_hasMore")) for item in raw)
        transport = "historical_fallback"
        unique: dict[tuple[str, str], JsonObject] = {}
        with self._stream_lock:
            queued = list(self._stream[ticker])
        for row in queued:
            if "articleId" in row:
                key = str(row.get('providerCode')) + ':' + str(row.get('articleId'))
                delivered = self._delivered[ticker].get(key)
                if (not delivered or self._delivered_versions[ticker].get(key) != list(_row_version(row))
                        or (until - datetime.fromisoformat(delivered)).total_seconds() >= 1800):
                    pair=(str(row.get('providerCode')),str(row.get('articleId')))
                    previous=unique.get(pair)
                    if previous is None or _row_version(row)[0]>_row_version(previous)[0] or (
                            _row_version(row)[0]==_row_version(previous)[0] and
                            (row.get('transport')=='tick_292' or previous.get('transport')!='tick_292')):
                        unique[pair]=row
        eligible = [
            row
            for row in unique.values()
            if (stamp := _published(row.get("time"))) is None
            or since <= stamp <= until + timedelta(minutes=5)
        ]
        eligible.sort(key=lambda row: _published(row.get("time")) or since, reverse=True)
        limit = self.settings.ibkr_news_max_articles_per_poll
        rows = eligible[:limit]
        emitted_keys = {(str(row.get("providerCode")), str(row.get("articleId"))) for row in rows}
        with self._stream_lock:
            self._stream[ticker] = [
                row
                for row in self._stream[ticker]
                if (self._delivered_versions[ticker].get(str(row.get('providerCode'))+':'+str(row.get('articleId'))) != list(_row_version(row))
                    or (str(row.get('providerCode'))+':'+str(row.get('articleId'))) not in self._delivered[ticker])
                and ((stamp := _published(row.get("time"))) is None or stamp >= since)
            ]
            # Selection is not durable acceptance. Keep selected rows until
            # on_page succeeds, but count only the not-yet-selected backlog.
            pending_count = sum(
                (str(row.get('providerCode')), str(row.get('articleId'))) not in emitted_keys
                for row in self._stream[ticker]
            )
        return rows, {
            "transport": transport,
            "provider_codes": [code for code, _ in app.providers],
            "provider_names": {code: name for code, name in app.providers},
            "has_more": has_more,
            "pending_count": pending_count,
            "errors": app.errors[error_start:][-10:],
        }

    def close(self) -> None:
        with self._lock:
            if self._app is not None:
                for request_id in self._subscriptions.values():
                    self._app.cancelMktData(request_id)
                self._app.disconnect()
            self._app = None
            self._subscriptions.clear()


def _parse_error_args(args: tuple[Any, ...]) -> tuple[int | None, str]:
    """Accept pre-10.33 and current 10.49 EWrapper.error callback layouts."""

    if len(args) >= 3 and not isinstance(args[1], str):
        try:
            return int(args[1]), str(args[2])
        except (TypeError, ValueError):
            return None, ""
    if len(args) >= 2:
        try:
            return int(args[0]), str(args[1])
        except (TypeError, ValueError):
            return None, ""
    return None, ""


def _published(value: object) -> datetime | None:
    if isinstance(value, (int, float)) or str(value).isdigit():
        timestamp = float(str(value))
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        try:
            return datetime.fromtimestamp(timestamp, UTC)
        except (OSError, OverflowError, ValueError):
            return None
    text = str(value or "").strip()
    for pattern in ("%Y%m%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f"):
        try:
            return datetime.strptime(text.removesuffix(" UTC").strip(), pattern).replace(tzinfo=UTC)
        except ValueError:
            pass
    return None


class IbkrNewsAdapter:
    def __init__(
        self, settings: DoxAgentSettings, gateway: IbkrNewsGatewayProtocol | None = None
    ) -> None:
        self.gateway = gateway or IbkrNewsGateway(settings)
        self._contexts = {}
        self._callbacks = {}
        self._callback_events = {}
        self._active_bindings = None
        self._article_slots = asyncio.Semaphore(getattr(settings, 'ibkr_news_article_concurrency', 4))
        self._sdk_executor = ThreadPoolExecutor(max_workers=24,thread_name_prefix='ibkr-news-sdk')
        self._downloads = {}
        if isinstance(self.gateway, IbkrNewsGateway):
            self.gateway.on_news = self._callback

    async def _sdk(self, fn, *args):
        queued=time.monotonic()
        context=copy_context()
        def execute():
            scheduler=sys.modules.get('doxagent.message_bus_v2.scheduler')
            timings=scheduler.POLL_TIMINGS.get() if scheduler is not None else None
            if timings is not None:
                timings['ibkr_executor_wait_ms']=timings.get('ibkr_executor_wait_ms',0)+round((time.monotonic()-queued)*1000)
            return fn(*args)
        work=functools.partial(context.run,execute)
        return await asyncio.get_running_loop().run_in_executor(self._sdk_executor,work)

    async def poll(self, context: PollContext) -> PollResult:
        from .poll_trace import REQUESTS
        request_offset = len(REQUESTS.get() or [])
        self._contexts[context.ticker] = (asyncio.get_running_loop(), context, REQUEST_GATE.get())
        since = context.requested_at - timedelta(hours=24)
        prior = context.checkpoint.get("last_sdk_until")
        if isinstance(self.gateway, IbkrNewsGateway):
            self.gateway._delivered[context.ticker].update(context.checkpoint.get('recent_sdk_articles', {}))
            self.gateway._delivered_versions[context.ticker].update(context.checkpoint.get('recent_sdk_versions',{}))
        if prior:
            since = max(since, datetime.fromisoformat(prior) - timedelta(minutes=5))
        admission_started=time.monotonic()
        async with context.request_permit():
            admission_wait_ms=round((time.monotonic()-admission_started)*1000)
            work = asyncio.create_task(
                self._sdk(self.gateway.poll, context.ticker, since, context.requested_at)
            )
            try:
                rows, metadata = await asyncio.shield(work)
            except asyncio.CancelledError:
                # A cancelled to_thread waiter does not stop its socket owner.
                # Drain before AdapterRegistry.close disconnects the gateway;
                # otherwise a queued poll may reconnect after close and retain
                # a non-daemon IBAPI reader during interpreter shutdown.
                await asyncio.gather(work, return_exceptions=True)
                raise
        metadata['sdk_admission_wait_ms']=admission_wait_ms
        if not isinstance(self.gateway, IbkrNewsGateway):
            return self._result(context, rows, metadata)
        receipts = [r for r in (REQUESTS.get() or [])[request_offset:]
                    if r.get('transport') == 'ibkr_sdk' and r.get('response_received_at')
                    and r.get('status') == 'CALLBACK_COMPLETE'
                    and r.get('proof_basis') == 'TRANSPORT_SEND']
        metadata['validated_request_ids'] = [r['physical_request_id'] for r in receipts]
        received = datetime.fromisoformat(receipts[-1]['response_received_at']) if receipts else context.requested_at
        if context.on_page is not None:
            # historicalNewsEnd proves the list. Article downloads use the
            # existing durable callback path, outside the 45-second list budget.
            with self.gateway._stream_lock:
                pending = len(self.gateway._stream[context.ticker])
            result = self._result(context, [], {**metadata, 'pending_count': pending})
            checkpoint = dict(context.checkpoint if pending else result.next_checkpoint)
            checkpoint['recent_sdk_articles'] = dict(self.gateway._delivered[context.ticker])
            checkpoint['recent_sdk_versions'] = dict(self.gateway._delivered_versions[context.ticker])
            self._callback(context.ticker)
            return result.model_copy(update={'next_checkpoint': checkpoint})
        completed = []
        async with aclosing(self._complete_rows(rows, self.gateway._app)) as batches:
            async for batch in batches:
                completed.extend(batch)
                if context.on_page:
                    result = self._result(context, batch, metadata)
                    recent = self._recent(context, batch)
                    await context.on_page(result.messages, observed_at=received,
                                          checkpoint={**context.checkpoint, 'recent_sdk_articles': recent},
                                          validated_request_ids=metadata['validated_request_ids'])
                    self._ack_rows(context.ticker, batch, recent)
        result = self._result(context, completed, metadata)
        if context.on_page:
            result = result.model_copy(update={'next_checkpoint': {
                **result.next_checkpoint, 'recent_sdk_articles': dict(self.gateway._delivered[context.ticker])}})
        return result

    async def _complete_rows(self, rows, app, gate=None):
        async def download(row):
            observation={}
            token=_NEWS_BODY_TRACE.set(observation)
            try:
                return await download_inner(row,observation)
            finally:
                _NEWS_BODY_TRACE.reset(token)
        async def download_inner(row,observation):
            async with self._article_slots:
                if gate is not None:
                    gate.check()
                work = asyncio.create_task(self._sdk(
                    self.gateway._article, app, str(row['providerCode']), str(row['articleId']),_row_version(row)))
                try:
                    kind, body = await asyncio.shield(work)
                except asyncio.CancelledError:
                    await asyncio.gather(work, return_exceptions=True)
                    raise
            return kind,body,observation
        async def complete(row):
            key=(str(row['providerCode']),str(row['articleId']),_row_version(row))
            task=self._downloads.get(key)
            if task is None:
                task=self._downloads[key]=asyncio.create_task(download(row))
            try:
                kind,body,observation=await asyncio.shield(task)
                return {**row,'articleType':kind,'sdk_body':observation,
                        **({'articleText':body} if body and kind==0 else {})}
            finally:
                if task.done() and self._downloads.get(key) is task:
                    self._downloads.pop(key,None)
        pending = {asyncio.create_task(complete(row)) for row in rows}
        tasks = set(pending)
        failure = None
        try:
            while pending:
                done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                batch = []
                for task in done:
                    try:
                        batch.append(task.result())
                    except Exception as exc:
                        failure = failure or exc
                if batch:
                    yield batch
            if failure:
                raise failure  # failed rows remain unacknowledged for reconciliation
        finally:
            for task in pending:
                task.cancel()
            # A cancelled waiter must not abandon its socket-owning thread.
            await asyncio.gather(*tasks, return_exceptions=True)

    def _recent(self, context, rows):
        with self.gateway._stream_lock:
            recent = {**context.checkpoint.get('recent_sdk_articles', {}),
                      **self.gateway._delivered[context.ticker]}
        recent.update({str(r['providerCode'])+':'+str(r['articleId']): utc_now().isoformat() for r in rows})
        return dict(list(recent.items())[-1000:])

    def _ack_rows(self, ticker, rows, recent):
        def version(row):
            return (str(row.get('providerCode')),str(row.get('articleId')),_row_version(row))
        acknowledged = {version(r) for r in rows}
        with self.gateway._stream_lock:
            remaining = [r for r in self.gateway._stream[ticker] if version(r) not in acknowledged]
            # A new tick for the same article during capture is a new observation,
            # not the old download's acknowledgement.
            for r in remaining:
                recent.pop(str(r['providerCode'])+':'+str(r['articleId']), None)
            self.gateway._delivered[ticker] = recent
            for row in rows:
                key=str(row['providerCode'])+':'+str(row['articleId'])
                self.gateway._delivered_versions[ticker][key]=list(_row_version(row))
            self.gateway._delivered_versions[ticker]={k:v for k,v in self.gateway._delivered_versions[ticker].items() if k in recent}
            self.gateway._stream[ticker] = remaining

    def _result(self, context, rows, metadata):
        since = context.requested_at - timedelta(hours=24)
        providers_value = metadata.get("provider_names")
        providers = (
            cast(dict[str, object], providers_value) if isinstance(providers_value, dict) else {}
        )
        messages: list[RawMessageInput] = []
        empty_count = 0
        for row in rows:
            published = _published(row.get("time"))
            if published is not None and (
                published < since or published > context.requested_at + timedelta(minutes=5)
            ):
                continue
            article_id = str(row.get("articleId") or "")
            provider_code = str(row.get("providerCode") or "IBKR")
            raw_body = str(row.get("articleText") or "").strip()
            link_match = re.search(
                r'https?://[^\s"<>]+', raw_body or str(row.get("extraData") or "")
            )
            body = None if row.get('articleType') == 0 and isinstance(row.get('articleText'), str) else (
                re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", raw_body))).strip() or None)
            url = (
                link_match.group(0).rstrip(".,)")
                if link_match
                else "https://www.interactivebrokers.com/en/trading/providers.php"
            )
            publisher = str(providers.get(provider_code) or provider_code)
            from .ibkr_identity import normalize_message
            message = normalize_message(
                RawMessageInput(
                    external_id=f"{provider_code}:{article_id}",
                    source_item_key=f"{provider_code}:{article_id}",
                    title=(
                        re.sub(r"^(?:\{[^}]+\}\s*)+", "", str(row.get("headline") or "")).strip()
                        or None
                    ),
                    body=body,
                    summary=None,
                    source=publisher,
                    publisher_name=publisher,
                    url=url,
                    published_at=published or context.requested_at,
                    publication_time_basis="EXACT" if published else "UNKNOWN_FIRST_SEEN",
                    raw_payload=row,
                    metadata={
                        "provider": "ibkr",
                        "identity_evidence": {
                            "id_kind": "provider_article",
                            "url_kind": "article" if link_match else "generic",
                        },
                        "provider_code": provider_code,
                        "article_id": article_id,
                        "canonical_url_available": bool(link_match),
                        "transport": row.get("transport"),
                        "acquisition_received_at": row.get("callback_at"),
                    },
                )
            )
            if message.metadata.get('ibkr_content_kind') == 'empty':
                empty_count += 1
            else:
                messages.append(message)
        return PollResult(
            messages=messages,
            next_checkpoint=(
                {"last_sdk_until": context.requested_at.isoformat()}
                if not metadata.get("has_more") and not metadata.get("errors")
                else context.checkpoint
            ),
            window_coverage="PARTIAL"
            if metadata.get("has_more") or metadata.get("pending_count") or metadata.get("errors")
            else "COMPLETE",
            acquisition_metadata={**metadata, 'ibkr_empty_filtered_count': empty_count},
        )

    def _callback(self, ticker):
        active = self._contexts.get(ticker)
        if active is None or active[1].on_page is None:
            return
        loop, context, gate = active

        def wake():
            if self._active_bindings is not None and context.binding.binding_id not in self._active_bindings:
                return
            try:
                if gate is not None:
                    gate.check()
            except CollectionStopped:
                return
            self._callback_events.setdefault(ticker,asyncio.Event()).set()
            if ticker not in self._callbacks or self._callbacks[ticker].done():
                self._callbacks[ticker] = asyncio.create_task(self._deliver_ticks(context, gate))

        if not loop.is_closed():
            loop.call_soon_threadsafe(wake)

    async def _deliver_ticks(self, context, gate=None):
        wake = self._callback_events.setdefault(context.ticker,asyncio.Event())
        running = {}
        async def deliver(row):
            app = self.gateway._app
            async with aclosing(self._complete_rows([row], app, gate)) as batches:
                async for batch in batches:
                    stamps=[datetime.fromisoformat(r['callback_at']) for r in batch if r.get('callback_at')]
                    received=min(stamps) if stamps else context.requested_at
                    active=self._contexts.get(context.ticker)
                    current_context=active[1] if active else context
                    current=current_context.model_copy(update={'requested_at':utc_now()})
                    result=self._result(current,batch,{'provider_names':dict(app.providers)})
                    await current_context.on_page(result.messages,observed_at=received,bootstrap=False)
                    self._ack_rows(context.ticker,batch,self._recent(context,batch))
        try:
            while True:
                wake.clear()
                for key, task in tuple(running.items()):
                    if task.done():
                        running.pop(key)
                        task.result()  # Failures stay unacknowledged for reconciliation.
                with self.gateway._stream_lock:
                    rows = [dict(r) for r in self.gateway._stream[context.ticker]
                        if self.gateway._delivered_versions[context.ticker].get(str(r['providerCode'])+':'+str(r['articleId'])) != list(_row_version(r))]
                for row in rows:
                    key=(str(row['providerCode']),str(row['articleId']),_row_version(row))
                    if key not in running and len(running)<12:
                        running[key]=asyncio.create_task(deliver(row))
                if not running:
                    return
                signal=asyncio.create_task(wake.wait())
                try:
                    await asyncio.wait((*running.values(),signal),return_when=asyncio.FIRST_COMPLETED)
                finally:
                    signal.cancel()
                    await asyncio.gather(signal,return_exceptions=True)
        except CollectionStopped:
            return
        except Exception:
            import logging
            logging.getLogger(__name__).exception('IBKR callback retained for reconciliation ticker=%s',context.ticker)
        finally:
            for task in running.values():
                task.cancel()
            await asyncio.gather(*running.values(),return_exceptions=True)

    async def close(self) -> None:
        if isinstance(self.gateway, IbkrNewsGateway):
            self.gateway.on_news = None
        self._contexts.clear()
        for task in self._callbacks.values():
            task.cancel()
        await asyncio.gather(*self._callbacks.values(), return_exceptions=True)
        await asyncio.gather(*self._downloads.values(),return_exceptions=True)
        self.gateway.close()
        self._sdk_executor.shutdown(wait=True,cancel_futures=True)


__all__ = [
    "IbkrNewsAdapter",
    "IbkrNewsGateway",
    "IbkrNewsGatewayProtocol",
    "_parse_error_args",
]
