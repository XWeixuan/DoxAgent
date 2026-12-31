"""Identified HTTP; host-shared 9 rps budget across SEC lanes, no Chrome."""

import asyncio
import json
import logging
import math
import os
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from doxagent.content_enrichment.transport import retry_after
from doxagent.settings import DoxAgentSettings

log = logging.getLogger(__name__)


class SecHttpError(RuntimeError):
    def __init__(self, reason, *, status=None, retry_seconds=0):
        super().__init__(reason)
        self.status = status
        self.retry_seconds = retry_seconds


@contextmanager
def locked(path):
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


async def _shared_denial(response):
    """403 also covers private/missing filing objects. Read only the denial prefix."""
    if response.status_code == 429:
        return True
    if any(response.headers.get(k) == "0" for k in ("ratelimit-remaining", "x-ratelimit-remaining")):
        return True
    prefix = bytearray()
    try:
        async with asyncio.timeout(1):
            async for block in response.aiter_bytes():
                prefix.extend(block[:8192 - len(prefix)])
                if len(prefix) >= 8192:
                    break
    except (httpx.HTTPError, TimeoutError):
        pass
    reason = b" ".join(prefix.lower().split())
    return any(marker in reason for marker in (
        b"request rate threshold exceeded", b"exceeded the sec's request rate threshold",
        b"too many requests", b"rate limit exceeded", b"undeclared automated tool",
    ))


class SecHttp:
    def __init__(self, lane="discovery", *, client=None, rate_root=None):
        settings = DoxAgentSettings()
        ua = settings.sec_user_agent
        if not ua or "@" not in ua or "example.com" in ua:
            raise ValueError("SEC_USER_AGENT requires an actual operator contact")
        self.lane = lane
        self._headers = {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
        self.client = client or self._new_client()
        self.owns_client = client is None
        self._active = {}
        self._retired = set()
        self._closing = set()
        self.root = Path(
            rate_root
            or os.environ.get("SEC_RATE_DIR")
            or (
                "/data/bus/sec-http"
                if Path("/data/bus").exists()
                else str(Path(tempfile.gettempdir()) / "doxagent-sec-http")
            )
        )
        self.root.mkdir(parents=True, exist_ok=True)
        self.slots = asyncio.Semaphore(4 if lane == "discovery" else 2)
        self._latest_lock = asyncio.Lock()
        self._latest_at = 0.0

    def _new_client(self):
        client = httpx.AsyncClient(
            headers=self._headers,
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(15, connect=5),
            limits=httpx.Limits(max_connections=4 if self.lane == "discovery" else 2,
                max_keepalive_connections=4 if self.lane == "discovery" else 2),
        )
        from ..poll_trace import httpx_request
        client.event_hooks['request'].append(httpx_request)
        return client

    @asynccontextmanager
    async def _lease(self):
        client = self.client
        if client is None:
            client = self.client = self._new_client()
        self._active[client] = self._active.get(client, 0) + 1
        try:
            yield client
        except (httpx.TimeoutException, TimeoutError, asyncio.CancelledError) as exc:
            # Include the enclosing execution deadline: outer cancellation can
            # preempt HTTPX PoolTimeout, leaving the old recovery branch unused.
            # Keep lane slots/rate state and never retry the interrupted request.
            if self.owns_client and self.client is client:
                self.client = None
                self._retired.add(client)
                log.warning('SEC HTTP generation retired after %s lane=%s', type(exc).__name__, self.lane)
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
            log.exception('SEC retired HTTP client cleanup failed')

    def _write_state(self, state):
        # The separate rate.lock remains held across replace; locking the JSON
        # inode itself would cease protecting readers after the rename.
        fd, name = tempfile.mkstemp(prefix="rate-", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(state, stream)
                stream.flush()
                # Pacing state is transient, not a business receipt. Atomic
                # replace under rate.lock is enough; no disk fsync per request.
            os.replace(name, self.root / "rate.json")
        finally:
            Path(name).unlink(missing_ok=True)

    def _read_state(self):
        path = self.root / "rate.json"
        if not path.exists():
            return {}
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(state, dict) or any(
                not isinstance(state.get(k, 0), (int, float))
                or not math.isfinite(state.get(k, 0))
                for k in ("discovery", "body", "cooldown", "global")
            ):
                raise ValueError("invalid rate state")
            if "denied" in state and (not isinstance(state["denied"], dict) or
                    any(not isinstance(v, (int, float)) or not math.isfinite(v)
                        for v in state["denied"].values())):
                raise ValueError("invalid SEC URL cooldown")
            return state
        except (ValueError, UnicodeError):
            # A previous interrupted/truncated write must not permanently stop
            # every ticker. Unknown prior throttling gets the normal 60s pause.
            state = {"cooldown": time.time() + 60}
            self._write_state(state)
            log.warning("SEC rate state repaired; shared 60s cooldown applied")
            return state

    def _reserve(self, *, priority=False, url=None):
        with locked(self.root / "rate.lock"):
            state = self._read_state()
            now = time.time()
            cooldown = state.get("cooldown", 0)
            if cooldown > now:
                raise SecHttpError("sec_rate_cooldown", retry_seconds=cooldown - now)
            if "denied" in state:
                denied = state["denied"]
                if denied.get(url, 0) > now:
                    raise SecHttpError("sec_url_cooldown", retry_seconds=denied[url] - now)
                state["denied"] = {k: v for k, v in denied.items() if v > now}
                if not state["denied"]:
                    del state["denied"]
            # All SEC lanes/processes share one 9/s budget, below the official
            # 10/s maximum. Do not partition 2.5/s discovery from idle BODY
            # capacity: 35 tickers/10s already require 3.5/s.
            at = max(now, state.get("global", max(state.get('discovery',0),state.get('body',0))))
            # Ordinary lists may use a slot only when it is due, never book
            # future slots ahead of an already identified filing. Index/BODY
            # can book the next slot across processes using this same file.
            # A waiting list only reads state; it adds no pacing-file writes.
            if not priority and at > now:
                return at - now, False
            state['global'] = at + 1 / 9
            state[self.lane] = at + 1 / 9
            self._write_state(state)
            return max(0, at - now), True

    def _cooldown(self, seconds, url=None):
        with locked(self.root / "rate.lock"):
            state = self._read_state()
            target, key = (state, "cooldown") if url is None else (state.setdefault("denied", {}), url)
            target[key] = max(target.get(key, 0), time.time() + seconds)
            self._write_state(state)

    async def get(self, url, *, headers=None, max_bytes=20 * 1024 * 1024, priority=False):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname not in {"www.sec.gov", "data.sec.gov"}:
            raise ValueError("sec_unapproved_url")
        from time import monotonic
        from ..schema import utc_now
        get_started_at=utc_now().isoformat()
        priority = priority or self.lane == 'body'
        started=monotonic()
        async with self.slots:
            slot_ms=(monotonic()-started)*1000
            if self.lane=='latest' and not priority:
                # Only list/recovery requests share the 2/s feed cap. A known
                # target's Index is latency-critical like BODY, not a poll.
                async with self._latest_lock:
                    await asyncio.sleep(max(0,self._latest_at-monotonic()))
                    self._latest_at=monotonic()+.5
            reserve_started=monotonic()
            while True:
                delay, reserved = await asyncio.to_thread(self._reserve, priority=priority, url=url)
                await asyncio.sleep(delay)
                if reserved:
                    break
            rate_ms=(monotonic()-reserve_started)*1000
            from ..scheduler import POLL_TIMINGS
            timings=POLL_TIMINGS.get()
            if timings is not None:
                timings['sec_rate_wait_ms']=round(timings.get('sec_rate_wait_ms',0)+rate_ms,3)
                timings['sec_slot_wait_ms']=round(timings.get('sec_slot_wait_ms',0)+slot_ms,3)
            granted_at=utc_now().isoformat()
            async with self._lease() as client, asyncio.timeout(20):
                async with client.stream("GET", url, headers=headers or {}) as response:
                    event=response.request.extensions.get('_bus_poll_event')
                    if event is not None:event.update(sec_lane=self.lane,sec_slot_wait_ms=round(slot_ms,3),
                        sec_rate_wait_ms=round(rate_ms,3),sec_get_started_at=get_started_at,
                        sec_rate_granted_at=granted_at)
                    if response.status_code in {403, 429}:
                        delay = max(60, retry_after(response.headers.get("retry-after")) or 0)
                        shared = await _shared_denial(response)
                        await asyncio.to_thread(self._cooldown, delay, None if shared else url)
                        if event is not None:
                            event.update(status_code=response.status_code,
                                         sec_cooldown_scope="global" if shared else "url")
                        raise SecHttpError(
                            f"sec_http_{response.status_code}",
                            status=response.status_code,
                            retry_seconds=delay,
                        )
                    if response.status_code == 304:
                        if event is not None:event.update(response_received_at=utc_now().isoformat(),status_code=304)
                        return response.status_code, dict(response.headers), b""
                    if response.status_code != 200:
                        raise SecHttpError(
                            f"sec_http_{response.status_code}", status=response.status_code
                        )
                    data = bytearray()
                    async for block in response.aiter_bytes():
                        data.extend(block)
                        if len(data) > max_bytes:
                            raise SecHttpError("sec_document_size_limit")
                    if not data:
                        raise SecHttpError("sec_empty_response")
                    if event is not None:event.update(response_received_at=utc_now().isoformat(),status_code=200,
                        validators={k:v for k,v in response.headers.items() if k.lower() in {'date','age','etag','last-modified','cache-control','expires','via','x-cache'}})
                    return 200, dict(response.headers), bytes(data)

    async def close(self):
        if self.owns_client:
            if self.client is not None:
                await self.client.aclose()
            if self._closing:
                await asyncio.gather(*self._closing)
