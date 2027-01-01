import asyncio
from ..execution_capacity import sized
from ..publisher_http import network_timeout
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import httpx

from ..schema import sha256_text
from .browser_pool import PublicBrowserPool

HEADERS = {
    "User-Agent": "DoxAgent-IR-Evaluation/1.0",
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}


class IrHttpError(ValueError):
    def __init__(self, status, detail="", *, retry_at=None, provider_retry=False):
        self.reason_code = "IR_HTTP_" + str(status)
        self.http_status = status
        self.retry_at = retry_at
        self.provider_retry = provider_retry
        super().__init__(self.reason_code + (": " + detail if detail else ""))


@dataclass
class Capture:
    status: int
    url: str
    body: str
    headers: dict
    bytes_received: int
    raw_bytes: bytes | None = None
    request_started_at: str | None = None

    @property
    def digest(self):
        return sha256_text(self.body)


class PublicHttp:
    def __init__(self, client=None):
        self.client = client
        self.clients={}
        self.owns_client = client is None
        self.host_slots = {}
        self.browser = PublicBrowserPool()
        self.routed_http = None
        self._active = {}
        self._retired = set()
        self._closing = set()

    def _client(self,host):
        if self.client is not None:return self.client
        if host not in self.clients:
            from ..poll_trace import httpx_request
            self.clients[host]=httpx.AsyncClient(headers=HEADERS,trust_env=False,follow_redirects=False,
                timeout=httpx.Timeout(8,connect=3,pool=1),
                limits=httpx.Limits(max_connections=sized(2,16),max_keepalive_connections=sized(2,4),keepalive_expiry=30),
                event_hooks={'request':[httpx_request]})
        return self.clients[host]

    @asynccontextmanager
    async def _lease(self, host):
        client = self._client(host)
        self._active[client] = self._active.get(client, 0) + 1
        try:
            yield client
        except httpx.PoolTimeout:
            from ..publisher_http import http_timing
            http_timing('ir_pool_timeout')
            # Our host admission already bounds use to the pool's capacity.
            # A pool acquisition timeout is evidence to retire this generation,
            # unlike waiting for role capacity or a DNS/connect timeout.
            if self.owns_client:
                if self.clients.get(host) is client:
                    self.clients.pop(host)
                self._retired.add(client)
            raise
        finally:
            self._active[client] -= 1
            if not self._active[client]:
                del self._active[client]
                if client in self._retired:
                    self._retired.remove(client)
                    task = asyncio.create_task(self._close_client(client))
                    self._closing.add(task)
                    task.add_done_callback(self._closing.discard)

    @staticmethod
    async def _close_client(client):
        try:
            async with asyncio.timeout(8):
                await client.aclose()
        except Exception:
            import logging
            logging.getLogger(__name__).exception('IR retired host client close failed')

    async def _stdlib(self, url, headers):
        work = asyncio.create_task(asyncio.to_thread(self._stdlib_read, url, headers))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # A cancelled await cannot stop a socket thread. Drain before giving
            # back its host/global permit, just like an admitted storage commit.
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            await asyncio.gather(work, return_exceptions=True)
            raise

    @staticmethod
    def _stdlib_read(url, headers, proxy=None, *, method='GET', data=None, binary=False):
        import http.client
        from ..poll_trace import request_started
        events=[]
        class WireSend:
            def send(self,data):
                if isinstance(data,(bytes,bytearray)) and data.startswith((method+' ').encode()) and not events:
                    events.append(request_started(method,url,'stdlib',admitted=True))
                return super().send(data)
        class Http(WireSend,http.client.HTTPConnection):pass
        class Https(WireSend,http.client.HTTPSConnection):pass
        class HttpHandler(urllib.request.HTTPHandler):
            def http_open(self,request):return self.do_open(Http,request)
        class HttpsHandler(urllib.request.HTTPSHandler):
            def https_open(self,request):return self.do_open(Https,request,context=self._context)
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        deadline = time.monotonic() + 12
        proxies = {"http": proxy, "https": proxy} if proxy else {}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies),HttpHandler(),HttpsHandler(), NoRedirect())
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": HEADERS["User-Agent"],
                "Accept": "*/*",
                "Accept-Encoding": "identity",
                **headers,
            },
            method=method, data=data,
        )
        from ..schema import utc_now
        from ..collection_override import check_request_allowed
        check_request_allowed()
        try:
            response = opener.open(request, timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            raw = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("IR public HTTP deadline")
                try:
                    response.fp.raw._sock.settimeout(min(8, remaining))
                except AttributeError:
                    pass
                chunk = response.read(65536)
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > 4 * 1024 * 1024:
                    raise ValueError("IR response exceeds 4 MiB")
            if response.status == 200 and response.length:
                raise http.client.IncompleteRead(bytes(raw), response.length)
            charset = response.headers.get_content_charset() or "utf-8"
            event=events[-1] if events else None
            if event is not None:
                event.update(response_received_at=utc_now().isoformat(), status_code=response.status,
                    validators={k.lower():v for k,v in response.headers.items() if k.lower() in {'date','age','etag','last-modified'}})
            return Capture(
                response.status,
                response.url,
                '' if binary else raw.decode(charset, errors="replace"),
                {k.lower(): v for k, v in response.headers.items()},
                len(raw),
                bytes(raw) if binary else None,
                request_started_at=event.get("request_started_at") if event else None,
            )

    async def fetch(self, spec, *, url=None, headers=None, binary=False):
        from ..poll_trace import REQUESTS, REQUEST_ROLE
        token = REQUESTS.set([]) if REQUESTS.get() is None else None
        role = REQUEST_ROLE.set('article') if token is not None else None
        try:
            capture = await self._fetch(spec, url=url, headers=headers, binary=binary)
            if spec.endpoint_id == "qubt.press" and url == spec.entry_url and capture.status == 200:
                # Explicit history / first baseline needs the complete latest
                # published year. Routine polls (url=None) use one request.
                from .quantum import rows
                latest = await asyncio.to_thread(rows, spec, capture.body)
                year = latest[0][1].split("/")[3]
                archive = spec.entry_url.rstrip("/") + "/" + year
                return await self._fetch(spec.model_copy(update={"entry_url": archive}))
            return capture
        finally:
            if token is not None:
                REQUEST_ROLE.reset(role)
                REQUESTS.reset(token)

    async def _fetch(self, spec, *, url=None, headers=None, binary=False):
        if spec.method == "browser" and url is None:
            status, body, final = await self.browser.fetch(spec)
            return Capture(status, final, body, {}, len(body.encode()))
        url = url or spec.entry_url
        listing = url == spec.entry_url
        if spec.parser_ref == "astspacemobile":
            from .astspacemobile import ORIGIN
            headers = {**(headers or {}), **ORIGIN}
        if listing and spec.endpoint_id == "aur.newsroom":
            from ..mobility_datacenter_http import aurora_newsroom
            from ..technology_sources import TechnologyHttp
            from ..publisher_http import HTTP_CONTEXT
            if self.routed_http is None:
                self.routed_http = TechnologyHttp(purpose="BODY")
            token = HTTP_CONTEXT.set("collector")
            try:
                result = await aurora_newsroom(self.routed_http)
                return Capture(result.status, spec.entry_url, result.text, result.headers,
                    len(result.text.encode()), request_started_at=getattr(result, "request_started_at", None))
            finally:
                HTTP_CONTEXT.reset(token)
        if listing and spec.parser_ref=='coinbase_blog' and urlsplit(url).hostname=='contentful.coinbase.com':
            from urllib.parse import urlencode
            from ..schema import utc_now
            # The proxy honors publicationDate filters, but ignores sys.updatedAt.
            # Query only already-published entries; verify real filter behavior,
            # rather than adding an ignored parameter that only freshens the edge.
            url += '&'+urlencode({'fields.publicationDate[lte]':utc_now().isoformat()})
        if listing and spec.endpoint_id == 'mu.newsroom' and spec.parser_parameters.get('fresh_poll_seconds'):
            bucket = int(time.time() / spec.parser_parameters['fresh_poll_seconds'])
            url += ('&' if '?' in url else '?') + '_ir_poll=' + str(bucket)
            headers = {**(headers or {}), 'Cache-Control': 'no-cache'}
        route = (spec.parser_parameters.get('http_route') if listing else
                 spec.parser_parameters.get('body_http_route') or spec.parser_parameters.get('http_route'))
        # The corporate newsroom and the IR feed link to the same official
        # releases. Only the investor-host BODY needs the verified IR route.
        if (not listing and not route and spec.endpoint_id == "mu.newsroom"
                and urlsplit(url).hostname == "investors.micron.com"):
            route = "us-standard-5"
        request_method=spec.parser_parameters.get('http_method','GET') if listing else 'GET'
        if route or request_method != 'GET':
            # Q4's feed works directly while its article pages require the
            # existing curl transport/egress. Keep RSS and BODY budgets separate.
            from ..technology_sources import TechnologyHttp, TechnologySource
            from ..publisher_http import HTTP_CONTEXT

            if urlsplit(url).hostname not in spec.allowed_article_hosts:
                raise ValueError("IR body host not approved")
            if self.routed_http is None:
                self.routed_http = TechnologyHttp(purpose="BODY")
            url = url.replace("http://", "https://", 1)
            recipe = TechnologySource(spec.endpoint_id,spec.display_name,
                urlsplit(url).hostname.removeprefix("www."),(url,),(),route=route or 'direct')
            token = HTTP_CONTEXT.set("collector" if listing else "body")
            try:
                result = await self.routed_http.fetch(url,recipe,headers=headers,method=request_method,binary=binary)
                return Capture(result.status,result.url,result.text,result.headers,len(result.raw_bytes) if binary and result.raw_bytes else len(result.text.encode()),getattr(result,"raw_bytes",None),request_started_at=getattr(result,"request_started_at",None))
            finally:
                HTTP_CONTEXT.reset(token)
        async with network_timeout(12):
            for _ in range(5):
                host = urlsplit(url).hostname
                if host not in spec.allowed_article_hosts:
                    raise ValueError("IR redirect host not approved")
                from ..execution_capacity import sized
                slots = self.host_slots.setdefault(host, asyncio.Semaphore(sized(2,16)))
                from ..publisher_http import http_budget, joint_permits
                async with joint_permits(slots,http_budget('collector' if listing else 'body')):
                    if host in spec.parser_parameters.get("urllib_hosts", []):
                        capture = await self._stdlib(url, headers or {})
                        if capture.status in {301, 302, 303, 307, 308}:
                            from urllib.parse import urljoin

                            url = urljoin(url, capture.headers["location"])
                            continue
                        return capture
                    from ..schema import utc_now
                    async with self._lease(host) as client, client.stream(
                        "GET", url, headers={**HEADERS, **(headers or {})}
                    ) as response:
                        from ..publisher_http import http_timing
                        http_timing('ir_body')
                        if response.status_code in {301, 302, 303, 307, 308}:
                            from urllib.parse import urljoin

                            url = urljoin(url, response.headers["location"])
                            continue
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            raw.extend(chunk)
                            if len(raw) > 4 * 1024 * 1024:
                                raise ValueError("IR response exceeds 4 MiB")
                        body = bytes(raw).decode(response.encoding or "utf-8", errors="replace")
                        event=response.request.extensions.get('_bus_poll_event')
                        if event is not None:
                            event.update(response_received_at=utc_now().isoformat(),status_code=response.status_code)
                        return Capture(
                            response.status_code,
                            str(response.url),
                            body,
                            dict(response.headers),
                            len(raw),
                            bytes(raw) if binary else None,
                            request_started_at=event.get("request_started_at") if event else None,
                        )
            raise ValueError("IR redirect limit")

    async def close(self):
        await self.browser.close()
        if self.routed_http is not None:
            await self.routed_http.close()
        for client in self.clients.values():await client.aclose()
        self.clients.clear()
        if self._closing:
            await asyncio.gather(*self._closing)
