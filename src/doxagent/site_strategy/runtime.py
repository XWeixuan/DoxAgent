"""Parent-owned HTTP sessions and persistent, single-writer browser profiles."""

from __future__ import annotations

from .storage import registry_io

import asyncio
import importlib.metadata
import inspect
import json
import logging
import os
import re
import time
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from doxagent.content_enrichment.quality import inspect_html
from doxagent.content_enrichment.transport import public_url
from doxagent.message_bus_v2.reuters_sources import (
    capture_reuters_search,
    wait_for_native_document_redirect,
)
from doxagent.message_bus_v2.yahoo_sources import capture_latest_news
from doxagent.resource_safety import SafetyStateReader

from .browser_runtime import BrowserRuntimeManager, RuntimeProvenance
from .repository import SiteStrategyRepository
from .resolver import SiteResolver
from .schema import (
    AccessCombination,
    AccessMode,
    AccessRequest,
    BrowserIdentitySpec,
    BrowserProfile,
    BrowserRuntimeKind,
    IdentityOperationalState,
    ProxyEgress,
    ResolvedSite,
    SitePurpose,
)

logger = logging.getLogger(__name__)
EXPECTED_PLAYWRIGHT_VERSION = "1.63.0"
EXPECTED_CHROMIUM_REVISION = "1243"
_BROWSER_TIMINGS = ContextVar("browser_stage_timings", default=None)


@dataclass
class RuntimeResponse:
    status_code: int
    final_url: str
    headers: dict[str, str]
    body: str = ""
    recipe_result: dict[str, object] | list[dict[str, object]] | None = None
    redirect_url: str | None = None
    reason: str | None = None
    retry_after_seconds: float | None = None
    provenance: RuntimeProvenance | None = None
    challenge_token: str | None = None
    challenge_target_id: str | None = None
    challenge_cleared: bool | None = None
    body_quality: str | None = None
    subscription_verified: bool = False
    recovery_id: str | None = None
    assessment: dict | None = None
    stage_timings: dict[str, int] = field(default_factory=dict)

    def __post_init__(self):
        if self.status_code or self.body or self.recipe_result is not None:
            # Record the captured document before gate/target teardown.
            self.stage_timings.setdefault("capture_acquired_epoch_ms",int(time.time()*1000))


class OwnerFileLock:
    """Portable non-blocking writer lock held by an open descriptor."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stream: Any | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream = self.path.open("a+", encoding="utf-8")
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write("\0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(  # type: ignore[attr-defined]
                    stream.fileno(),
                    fcntl.LOCK_EX | fcntl.LOCK_NB,  # type: ignore[attr-defined]
                )
        except OSError as exc:
            stream.close()
            raise RuntimeError(f"writer lock is already held: {self.path.name}") from exc
        stream.seek(0)
        stream.truncate()
        stream.write(str(os.getpid()))
        stream.flush()
        self._stream = stream

    def release(self) -> None:
        if self._stream is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._stream.seek(0)
                msvcrt.locking(self._stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(  # type: ignore[attr-defined]
                    self._stream.fileno(),
                    fcntl.LOCK_UN,  # type: ignore[attr-defined]
                )
        finally:
            self._stream.close()
            self._stream = None


def profile_browser_processes(directory: Path) -> list[dict]:
    if os.name != "posix":
        return []
    from .supervisor_state import process_record

    records = []
    expected = f"--user-data-dir={directory.resolve()}"
    for item in Path("/proc").iterdir():
        if item.name.isdigit():
            record = process_record(int(item.name))
            if (
                record
                and expected in record["arguments"]
                and not any(argument.startswith("--type=") for argument in record["arguments"])
            ):
                records.append(record)
    return records


def clear_profile_runtime_links(directory: Path) -> None:
    """Clear only ephemeral Chrome links after acquiring the Profile writer lock.

    Container replacement changes the hostname and /tmp namespace. Chrome treats
    the old hostname in SingletonLock as a remote live owner instead of recovering
    it. The application flock, not that stale link, is the writer authority.
    Validate the whole set before removing anything; never delete ordinary files.
    """
    paths = [directory / name for name in ("SingletonLock", "SingletonSocket", "SingletonCookie")]
    # A controller can die while its native Chrome survives. The application
    # flock alone is therefore not proof that this directory has no writer.
    if os.name == "posix":
        expected = str(directory.resolve())
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                arguments = (proc / "cmdline").read_bytes().split(b"\0")
            except (OSError, PermissionError):
                continue
            if any(
                arg.decode(errors="replace") == f"--user-data-dir={expected}" for arg in arguments
            ):
                raise RuntimeError("profile_busy_live_chrome_writer")
    if any(path.exists() and not path.is_symlink() for path in paths):
        raise RuntimeError("profile_busy_unknown_singleton")
    for path in paths:
        if path.is_symlink():
            path.unlink()


@dataclass
class _BrowserEntry:
    profile: BrowserProfile
    egress: ProxyEgress
    context: Any
    cdp: _RawBrowserCDP
    owner_lock: OwnerFileLock
    last_used: float
    active_pages: int = 0
    pages_opened: int = 0
    closing: bool = False
    instance_id: str = field(default_factory=lambda: uuid4().hex)


@dataclass
class _PopupPolicy:
    allowed: Any
    blocked: Any


class _RawBrowserCDP:
    """Loopback-only CDP attachment for pre-navigation popup document checks."""

    def __init__(self, websocket_url: str) -> None:
        self.websocket_url = websocket_url
        self._socket: Any | None = None
        self._reader: asyncio.Task[None] | None = None
        self._counter = 0
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._policies: dict[str, _PopupPolicy] = {}
        self._owned_targets: set[str] = set()
        self._children: dict[str, tuple[str, str, _PopupPolicy]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._popup_control = False

    @property
    def connected(self) -> bool:
        return self._socket is not None and self._reader is not None and not self._reader.done()

    async def start(self, *, manage_popups: bool = True) -> None:
        from websockets.asyncio.client import connect

        # Native DOM observations may include the same bounded article HTML as
        # the 21MB worker frame. The old metadata-only 2MB limit would disconnect
        # this shared owner channel on an otherwise valid larger document.
        self._socket = await connect(self.websocket_url, max_size=21_000_000)
        self._reader = asyncio.create_task(self._read())
        if not manage_popups:
            return  # Browser-level cleanup must not pause or attach live human pages.
        self._popup_control = True
        await self.send(
            "Target.setAutoAttach",
            {
                "autoAttach": True,
                "waitForDebuggerOnStart": True,
                "flatten": True,
                "filter": [{"type": "page"}, {"exclude": True}],
            },
        )

    def register(self, target_id: str, policy: _PopupPolicy) -> None:
        self._policies[target_id] = policy

    async def unregister(self, target_id: str) -> None:
        self._policies.pop(target_id, None)
        sessions = [
            session_id
            for session_id, (root_id, _, _) in self._children.items()
            if root_id == target_id
        ]
        for session_id in sessions:
            self._children.pop(session_id, None)
            try:
                await self.send("Fetch.disable", session_id=session_id)
            except Exception:
                pass

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        if not self.connected:
            raise RuntimeError("raw CDP connection is closed")
        self._counter += 1
        command_id = self._counter
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[command_id] = future
        message: dict[str, Any] = {"id": command_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        try:
            await self._socket.send(json.dumps(message))
            async with asyncio.timeout(5):
                return await future
        finally:
            self._pending.pop(command_id, None)

    async def close(self, *, close_owned: bool = True) -> None:
        if self._socket is None:
            return
        try:
            for target_id in tuple(self._owned_targets) if close_owned else ():
                try:
                    await self.send("Target.closeTarget", {"targetId": target_id})
                    self._owned_targets.discard(target_id)
                except Exception:
                    logger.warning("owned target cleanup failed target=%s", target_id)
            if self._popup_control:
                await self.send(
                    "Target.setAutoAttach",
                    {"autoAttach": False, "waitForDebuggerOnStart": False, "flatten": True},
                )
        except Exception:
            pass
        finally:
            await self._close_transport()

    async def detach_transport(self) -> None:
        """Disconnect control without asserting ownership of any live target."""
        await self.close(close_owned=False)

    async def _close_transport(self) -> None:
        socket, self._socket = self._socket, None
        try:
            await socket.close()
        finally:
            await self._finish_tasks()

    async def _finish_tasks(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
            self._reader = None
        if self._tasks:
            for task in tuple(self._tasks):
                task.cancel()
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        for future in self._pending.values():
            if not future.done():
                future.set_exception(RuntimeError("raw CDP connection closed"))
        self._pending.clear()

    async def _read(self) -> None:
        assert self._socket is not None
        try:
            async for raw in self._socket:
                payload = json.loads(raw)
                command_id = payload.get("id")
                if isinstance(command_id, int):
                    future = self._pending.get(command_id)
                    if future is not None and not future.done():
                        if "error" in payload:
                            future.set_exception(RuntimeError(str(payload["error"])))
                        else:
                            future.set_result(dict(payload.get("result") or {}))
                    continue
                method = payload.get("method")
                if method == "Target.attachedToTarget":
                    self._track(self._attached(dict(payload.get("params") or {})))
                elif method == "Fetch.requestPaused":
                    session_id = str(payload.get("sessionId") or "")
                    self._track(self._paused(session_id, dict(payload.get("params") or {})))
        except Exception as exc:
            for future in self._pending.values():
                if not future.done():
                    future.set_exception(exc)

    def _track(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)

    def _task_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            count = getattr(self, "_task_errors", 0) + 1
            self._task_errors = count
            if count <= 3 or count % 100 == 0:
                logger.warning(
                    "raw CDP task failure count=%s error=%s", count, type(error).__name__
                )

    async def _attached(self, event: dict[str, Any]) -> None:
        session_id = str(event.get("sessionId") or "")
        target = dict(event.get("targetInfo") or {})
        target_id = str(target.get("targetId") or "")
        opener_id = str(target.get("openerId") or "")
        policy = self._policies.get(opener_id)
        if not session_id:
            return
        if target.get("type") != "page" or policy is None:
            for attempt in range(2):
                try:
                    await self.send("Runtime.runIfWaitingForDebugger", session_id=session_id)
                    break
                except Exception:
                    if attempt:
                        logger.warning(
                            "raw CDP unmanaged target resume failed target=%s session=%s",
                            target_id,
                            session_id,
                        )
            return
        try:
            await self.send(
                "Fetch.enable",
                {
                    "patterns": [
                        {"urlPattern": "http://*/*", "resourceType": "Document"},
                        {"urlPattern": "https://*/*", "resourceType": "Document"},
                    ]
                },
                session_id=session_id,
            )
            tree = await self.send("Page.getFrameTree", session_id=session_id)
            frame_id = str(tree["frameTree"]["frame"]["id"])
            self._children[session_id] = (opener_id, frame_id, policy)
            await self.send("Runtime.runIfWaitingForDebugger", session_id=session_id)
        except Exception:
            policy.blocked(
                str(target.get("url") or target_id or "popup_gate_initialization_failed")
            )

    async def _paused(self, session_id: str, event: dict[str, Any]) -> None:
        child = self._children.get(session_id)
        if child is None:
            return
        _, root_frame_id, policy = child
        request_id = str(event.get("requestId") or "")
        frame_id = str(event.get("frameId") or "")
        url = str(event.get("request", {}).get("url") or "")
        is_main = not frame_id or frame_id == root_frame_id
        if not is_main:
            await self.send(
                "Fetch.continueRequest", {"requestId": request_id}, session_id=session_id
            )
            return
        allowed = False
        if is_main:
            try:
                allowed = bool(await policy.allowed(url))
            except Exception:
                allowed = False
        if allowed:
            await self.send(
                "Fetch.continueRequest", {"requestId": request_id}, session_id=session_id
            )
            return
        policy.blocked(url)
        await self.send(
            "Fetch.failRequest",
            {"requestId": request_id, "errorReason": "BlockedByClient"},
            session_id=session_id,
        )


class PersistentBrowserPool:
    """LRU pool whose Profile lease and OS lock share one lifetime."""

    def __init__(
        self,
        root: Path,
        *,
        headless: bool,
        channel: str | None,
        max_processes: int,
        max_pages: int,
        idle_seconds: float,
        safety_path: Path | None = None,
    ) -> None:
        self.root = root
        self.headless = headless
        self.channel = channel
        self.max_processes = max(1, max_processes)
        self.idle_seconds = max(1, idle_seconds)
        self._page_slots = asyncio.Semaphore(max(1, max_pages))
        self._entries: OrderedDict[str, _BrowserEntry] = OrderedDict()
        self._lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._profile_start_locks: dict[str, asyncio.Lock] = {}
        self._unclean_entries: list[_BrowserEntry] = []
        self._starting = 0
        self.target_owner = None
        self._identity_ids = {}
        self._playwright: Any | None = None
        self._owner_lock = OwnerFileLock(root / ".owner.lock")
        self._safety = SafetyStateReader(safety_path)
        self._stopping = False

    @property
    def driver_ready(self) -> bool:
        return self._playwright is not None and not self._stopping and self.driver_exit_code is None

    @property
    def driver_exit_code(self) -> int | None:
        """Report a dead Playwright driver even when its Python wrapper remains set."""
        if self._playwright is None:
            return None
        impl = getattr(self._playwright, "_impl_obj", None)
        connection = getattr(impl, "_connection", None)
        transport = getattr(connection, "_transport", None)
        process = getattr(transport, "_proc", None)
        return None if process is None else process.returncode

    async def start(self) -> None:
        async with self._start_lock:
            if self._playwright is not None:
                if self.driver_exit_code is not None:
                    raise RuntimeError(f"playwright_driver_exited:{self.driver_exit_code}")
                return
            if self._stopping:
                raise RuntimeError("browser_pool_stopping")
            self.root.mkdir(parents=True, exist_ok=True)
            self._owner_lock.acquire()
            try:
                from playwright.async_api import async_playwright

                installed = importlib.metadata.version("playwright")
                if installed != EXPECTED_PLAYWRIGHT_VERSION:
                    raise RuntimeError(
                        f"playwright version mismatch: {installed} != {EXPECTED_PLAYWRIGHT_VERSION}"
                    )
                self._playwright = await async_playwright().start()
                observer = getattr(self, "control_observer", None)
                if observer:
                    process = self._playwright._impl_obj._connection._transport._proc
                    await observer(process.pid)
                executable = str(self._playwright.chromium.executable_path)
                if f"chromium-{EXPECTED_CHROMIUM_REVISION}" not in executable.replace("\\", "/"):
                    raise RuntimeError(
                        "bundled Chromium revision does not match the controlled browser manifest"
                    )
            except Exception:
                if self._playwright is not None:
                    await self._playwright.stop()
                    self._playwright = None
                self._owner_lock.release()
                raise

    async def close(self) -> None:
        self._stopping = True
        async with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
            for entry in entries:
                entry.closing = True
        errors: list[Exception] = []
        for entry in entries:
            try:
                await self._close_entry(entry, reason="service_shutdown")
            except Exception as exc:
                errors.append(exc)
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:
                errors.append(exc)
            finally:
                self._playwright = None
        if errors:
            raise RuntimeError(f"{len(errors)} browser contexts failed graceful close") from errors[
                0
            ]
        self._owner_lock.release()

    async def close_idle(self) -> int:
        cutoff = time.monotonic() - self.idle_seconds
        async with self._lock:
            keys = [
                key
                for key, entry in self._entries.items()
                if entry.active_pages == 0 and not entry.closing and entry.last_used < cutoff
            ]
            entries = [self._entries.pop(key) for key in keys]
            for entry in entries:
                entry.closing = True
        for entry in entries:
            await self._close_entry(entry, reason="idle_timeout")
        return len(entries)

    async def page(
        self,
        profile: BrowserProfile,
        egress: ProxyEgress,
        *,
        max_context_pages: int | None = None,
    ) -> _PageLease:
        await self.start()
        await self._page_slots.acquire()
        try:
            entry = await self._entry(profile, egress, max_context_pages=max_context_pages)
            async with self._lock:
                if self._entries.get(profile.profile_id) is not entry or entry.closing:
                    raise RuntimeError("browser_profile_closing")
                entry.active_pages += 1
                entry.last_used = time.monotonic()
            try:
                if self.target_owner:
                    identity_id = self._identity_ids.get(profile.profile_id, profile.profile_id)
                    allocation = await self.target_owner.event(
                        "allocate",
                        {
                            "identity_id": identity_id,
                            "instance_id": f"managed:{identity_id}:{entry.instance_id}",
                            "epoch": 0,
                        },
                    )
                    marker = "about:blank#doxagent-" + allocation["allocation_id"]
                    created = await entry.cdp.send(
                        "Target.createTarget", {"url": marker, "background": True}
                    )
                    target_id = str(created["targetId"])
                    entry.cdp._owned_targets.add(target_id)
                    await self.target_owner.event(
                        "bind",
                        {"allocation_id": allocation["allocation_id"], "target_id": target_id},
                    )
                    while True:
                        page = next((p for p in entry.context.pages if p.url == marker), None)
                        if page is not None:
                            break
                        await asyncio.sleep(0.01)
                    page._doxagent_target_id = target_id
                    page._doxagent_allocation_id = allocation["allocation_id"]
                    page._doxagent_target_owner = self.target_owner
                else:
                    page = await entry.context.new_page()
            except BaseException:
                async with self._lock:
                    entry.active_pages -= 1
                raise
            async with self._lock:
                entry.pages_opened += 1
            return _PageLease(page, entry, self)
        except BaseException:
            self._page_slots.release()
            raise

    async def _entry(
        self,
        profile: BrowserProfile,
        egress: ProxyEgress,
        *,
        max_context_pages: int | None = None,
    ) -> _BrowserEntry:
        start_lock = self._profile_start_locks.setdefault(profile.profile_id, asyncio.Lock())
        async with start_lock:
            return await self._entry_serialized(
                profile, egress, max_context_pages=max_context_pages
            )

    async def _entry_serialized(
        self,
        profile: BrowserProfile,
        egress: ProxyEgress,
        *,
        max_context_pages: int | None = None,
    ) -> _BrowserEntry:
        while True:
            retire: _BrowserEntry | None = None
            retire_reason = "capacity_or_egress_change"
            wait_for_capacity = False
            async with self._lock:
                if self._stopping:
                    raise RuntimeError("browser_pool_stopping")
                entry = self._entries.get(profile.profile_id)
                if entry is not None and entry.egress.egress_id != egress.egress_id:
                    raise RuntimeError("profile attempted to change bound egress")
                browser = getattr(entry.context, "browser", None) if entry is not None else None
                if entry is not None and (
                    (browser is not None and not browser.is_connected())
                    or not getattr(entry.cdp, "connected", True)
                ):
                    if entry.active_pages:
                        raise RuntimeError("browser_disconnected_while_profile_busy")
                    retire = self._entries.pop(profile.profile_id)
                    retire.closing = True
                    entry = None
                if entry is not None and entry.egress.generation != egress.generation:
                    if entry.active_pages:
                        raise RuntimeError("egress_changed_while_profile_busy")
                    retire = self._entries.pop(profile.profile_id)
                    retire.closing = True
                    entry = None
                if (
                    entry is not None
                    and max_context_pages is not None
                    and entry.pages_opened >= max_context_pages
                    and entry.active_pages == 0
                ):
                    retire = self._entries.pop(profile.profile_id)
                    retire.closing = True
                    retire_reason = "page_use_limit"
                    entry = None
                if entry is not None:
                    self._entries.move_to_end(profile.profile_id)
                    return entry
                if retire is None and len(self._entries) + self._starting >= self.max_processes:
                    victim_key = next(
                        (
                            key
                            for key, value in self._entries.items()
                            if value.active_pages == 0 and not value.closing
                        ),
                        None,
                    )
                    if victim_key is None:
                        wait_for_capacity = True
                    else:
                        retire = self._entries.pop(victim_key)
                        retire.closing = True
                if retire is None and not wait_for_capacity:
                    self._starting += 1
            if wait_for_capacity:
                reclaim = getattr(self, "release_idle_body", None)
                if reclaim is not None and await reclaim():
                    continue
                await asyncio.sleep(0.05)
                continue
            if retire is not None:
                if retire_reason == "page_use_limit":
                    logger.info(
                        "recycling profile %s after %s pages",
                        retire.profile.profile_id,
                        retire.pages_opened,
                    )
                await self._close_entry(retire, reason=retire_reason)
                continue
            break
        try:
            # Site/identity admission already bounds actual browser work. A
            # global pressure flag must not hold an admitted cold start forever.
            assert self._playwright is not None
            directory = self.root / profile.directory_key
            directory.mkdir(parents=True, exist_ok=True)
            profile_lock = OwnerFileLock(
                self.root / ".profile-locks" / f"{profile.directory_key}.lock"
            )
            profile_lock.acquire()
            context: Any | None = None
            try:
                # Finish a previously fenced native shutdown before Profile reuse.
                # Login/cookies and identity configuration stay in the same directory.
                manifest_path = directory/'doxagent-profile-manifest.json'
                if os.name == 'posix' and manifest_path.is_file():
                    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                    if manifest.get('stopping'):
                        from .supervisor_state import process_record, finish_owned_children
                        root = manifest.get('chrome_process')
                        live = process_record(root['pid']) if root else None
                        if live and live['start_time'] == root['start_time']:
                            raise RuntimeError('previous_managed_instance_still_exiting')
                        if not await finish_owned_children(manifest.get('pending_children',[]),force=True):
                            raise RuntimeError('previous_managed_children_still_exiting')
                        from doxagent.v2_read.maintenance import atomic_json
                        manifest.update(stopping=False,pending_children=[],chrome_process=None,clean_shutdown=True)
                        atomic_json(manifest_path,manifest)
                clear_profile_runtime_links(directory)
                context = await self._playwright.chromium.launch_persistent_context(
                    str(directory),
                    headless=self.headless,
                    channel=self.channel or None,
                    proxy={"server": egress.endpoint},
                    accept_downloads=False,
                    no_viewport=True,
                    locale=profile.environment.locale,
                    timezone_id=profile.environment.timezone_id,
                    chromium_sandbox=True,
                    ignore_default_args=[
                        "--disable-dev-shm-usage",
                        "--disable-background-networking",
                        "--disable-component-extensions-with-background-pages",
                        "--disable-back-forward-cache",
                    ],
                    args=[
                        f"--window-size={profile.environment.window_width},{profile.environment.window_height}",
                        "--proxy-bypass-list=<-loopback>",
                        "--disable-quic",
                        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                        "--webrtc-ip-handling-policy=disable_non_proxied_udp",
                        "--remote-debugging-port=0",
                        "--disk-cache-size=268435456",
                        "--disable-domain-reliability",
                        "--disable-features=SegmentationPlatform,OptimizationHints,OptimizationGuideModelDownloading,OptimizationTargetPrediction",
                    ],
                )
                cdp = await self._connect_profile_cdp(directory)
            except Exception:
                if context is not None:
                    await context.close()
                profile_lock.release()
                raise
        finally:
            async with self._lock:
                self._starting -= 1
        entry = _BrowserEntry(profile, egress, context, cdp, profile_lock, time.monotonic())
        async with self._lock:
            if self._stopping or profile.profile_id in self._entries:
                entry.closing = True
            else:
                self._entries[profile.profile_id] = entry
                self._write_manifest(profile, egress, clean_shutdown=False)
                return entry
        await self._close_entry(entry, reason="duplicate_or_stopping")
        raise RuntimeError("browser_profile_start_race")

    async def close_profile_if_idle(self, profile_id: str, *, reason: str) -> bool:
        async with self._lock:
            entry = self._entries.get(profile_id)
            if entry is None:
                return True
            if entry.active_pages:
                return False
            self._entries.pop(profile_id)
            entry.closing = True
        await self._close_entry(entry, reason=reason)
        return True

    async def _close_entry(self, entry: _BrowserEntry, *, reason: str) -> None:
        error: Exception | None = None
        try:
            await entry.cdp.close()
        except Exception as exc:
            logger.warning("profile %s CDP close failed: %s", entry.profile.profile_id, exc)
        try:
            try:
                await entry.context.close(reason=reason)
            except TypeError:
                await entry.context.close()
        except Exception as exc:
            error = exc
        if error is not None:
            # Keep the OS lock descriptor reachable. Starting a second writer after an
            # uncertain close is more dangerous than requiring a process restart.
            self._unclean_entries.append(entry)
            logger.error("profile %s failed graceful close: %s", entry.profile.profile_id, error)
            raise error
        entry.owner_lock.release()
        self._write_manifest(entry.profile, entry.egress, clean_shutdown=True)

    @staticmethod
    async def _connect_profile_cdp(directory: Path) -> _RawBrowserCDP:
        active_port = directory / "DevToolsActivePort"
        for _ in range(100):
            if active_port.is_file():
                lines = active_port.read_text(encoding="utf-8").splitlines()
                if (
                    len(lines) >= 2
                    and lines[0].isdigit()
                    and lines[1].startswith("/devtools/browser/")
                ):
                    connection = _RawBrowserCDP(f"ws://127.0.0.1:{lines[0]}{lines[1]}")
                    await connection.start()
                    return connection
            await asyncio.sleep(0.05)
        raise RuntimeError("browser loopback CDP endpoint did not become ready")

    def _write_manifest(
        self, profile: BrowserProfile, egress: ProxyEgress, *, clean_shutdown: bool
    ) -> None:
        directory = self.root / profile.directory_key
        manifest = directory / "doxagent-profile-manifest.json"
        temporary = manifest.with_suffix(".json.tmp")
        previous = {}
        try:
            previous = json.loads(manifest.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        connection = getattr(getattr(self._playwright, "_impl_obj", None), "_connection", None)
        node = getattr(getattr(connection, "_transport", None), "_proc", None)
        root = None if clean_shutdown else next(
            (
                p
                for p in profile_browser_processes(directory)
                if p["parent_pid"] == getattr(node, "pid", None)
            ),
            None,
        )
        temporary.write_text(
            json.dumps(
                {
                    **previous,
                    "profile_id": profile.profile_id,
                    "site_id": profile.site_id,
                    "egress_id": egress.egress_id,
                    "egress_generation": egress.generation,
                    "playwright_version": EXPECTED_PLAYWRIGHT_VERSION,
                    "chromium_revision": EXPECTED_CHROMIUM_REVISION,
                    "environment": profile.environment.model_dump(mode="json"),
                    "clean_shutdown": clean_shutdown,
                    "updated_at_epoch": time.time(),
                    "chrome_process": root
                    or (previous.get("chrome_process") if not clean_shutdown else None),
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
        os.replace(temporary, manifest)


async def _close_owned_page(page: Any, cdp: _RawBrowserCDP, *, timeout_seconds: float = 5,
                            owner_ref: str | None = None, confirm_native: bool = False) -> None:
    """Bound cleanup separately: cancellation does not bound awaited finally blocks."""
    target_id = getattr(page, "_doxagent_target_id", None)
    owner = getattr(page, "_doxagent_target_owner", None)
    allocation_id = getattr(page, "_doxagent_allocation_id", None)
    if owner and allocation_id:
        claim = await owner.event("close_claim", {"allocation_id": allocation_id, "owner_ref": owner_ref})
        if not claim["claimed"]:
            return  # A completed handoff wins over this old connection's finally.
    if target_id:
        # Physical absence, including a lost ACK, is the completion criterion.
        from .targets import close_native_target
        await close_native_target(cdp, target_id)
        getattr(cdp, "_owned_targets", set()).discard(target_id)
        if owner and allocation_id:
            await owner.event("state", {"allocation_id": allocation_id, "state": "CLOSED"})
        return
    try:
        async with asyncio.timeout(timeout_seconds):
            await page.close()
    except TimeoutError:
        target_id = getattr(page, "_doxagent_target_id", None)
        if not target_id:
            raise RuntimeError("browser_page_cleanup_timeout") from None
        logger.warning("page close timed out; closing owned CDP target %s", target_id)
        async with asyncio.timeout(5):
            await cdp.send("Target.closeTarget", {"targetId": target_id})


class _PageLease:
    def __init__(self, page: Any, entry: _BrowserEntry, pool: PersistentBrowserPool) -> None:
        self.page = page
        self.entry = entry
        self.pool = pool
        self._closed = False

    async def __aenter__(self) -> Any:
        return self.page

    async def abandon(self) -> None:
        """Transfer a live page to human ownership without retaining capacity."""
        if self._closed:
            return
        self._closed = True
        self.entry.cdp._owned_targets.discard(getattr(self.page, "_doxagent_target_id", None))
        async with self.pool._lock:
            self.entry.active_pages -= 1
            self.entry.last_used = time.monotonic()
        self.pool._page_slots.release()

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self._closed:
            return
        try:
            await _close_owned_page(self.page, self.entry.cdp)
        except BaseException:
            owner = getattr(self.page, "_doxagent_target_owner", None)
            allocation = getattr(self.page, "_doxagent_allocation_id", None)
            if owner and allocation:
                await owner.event("state", {"allocation_id": allocation,
                    "state": "CLOSE_PENDING", "cleanup_failed": True})
            raise
        self._closed = True
        async with self.pool._lock:
            self.entry.active_pages -= 1
            self.entry.last_used = time.monotonic()
        self.pool._page_slots.release()


class _DocumentNavigationGate:
    """CDP document-only gate; subresources stay native and cacheable."""

    def __init__(
        self,
        page: Any,
        resolver: SiteResolver,
        resolved: ResolvedSite,
        browser_cdp: _RawBrowserCDP,
    ) -> None:
        self.page = page
        self.resolver = resolver
        self.resolved = resolved
        self.browser_cdp = browser_cdp
        self.session: Any | None = None
        self.root_target_id: str | None = None
        self.root_frame_id: str | None = None
        self.blocked: list[str] = []
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self.session = await self.page.context.new_cdp_session(self.page)
        tree = await self.session.send("Page.getFrameTree")
        self.root_frame_id = str(tree["frameTree"]["frame"]["id"])
        target = await self.session.send("Target.getTargetInfo")
        self.root_target_id = str(target["targetInfo"]["targetId"])
        self.page._doxagent_target_id = self.root_target_id
        self.session.on("Fetch.requestPaused", self._dispatch)
        await self.session.send(
            "Fetch.enable",
            {
                "patterns": [
                    {"urlPattern": "http://*/*", "resourceType": "Document"},
                    {"urlPattern": "https://*/*", "resourceType": "Document"},
                ]
            },
        )
        self.browser_cdp.register(
            self.root_target_id,
            _PopupPolicy(allowed=self._allowed, blocked=self.blocked.append),
        )

    def _track(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _dispatch(self, event: dict[str, Any]) -> None:
        self._track(self._handle(event))

    async def _allowed(self, url: str) -> bool:
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"}:
            return True
        try:
            await public_url(url, trusted_proxy_dns=True)
        except ValueError:
            return False
        target = (await registry_io(self.resolver.resolve, url))
        host = parsed.hostname or ""
        original = self.resolved.match_evidence.get('host', '')
        if (self.resolved.site_id == 'generic' and original
                and host.removeprefix('www.') == original.removeprefix('www.')):
            # Public publisher canonical www redirects are the same publisher,
            # not a cross-site navigation. public_url validation still applies.
            return True
        return target.runtime_key == self.resolved.runtime_key or (await registry_io(self.resolver.supports_host,
            self.resolved.site_id, host
        ))

    async def _handle(self, event: dict[str, Any]) -> None:
        assert self.session is not None
        request_id = str(event["requestId"])
        url = str(event.get("request", {}).get("url", ""))
        is_main = not event.get("frameId") or str(event.get("frameId")) == self.root_frame_id
        try:
            if is_main and not await self._allowed(url):
                self.blocked.append(url)
                await self.session.send(
                    "Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"}
                )
                return
            await self.session.send("Fetch.continueRequest", {"requestId": request_id})
        except Exception:
            try:
                await self.session.send(
                    "Fetch.failRequest", {"requestId": request_id, "errorReason": "BlockedByClient"}
                )
            except Exception:
                pass

    async def close(self) -> None:
        if self.session is None:
            return
        for task in tuple(self._tasks):
            task.cancel()
        try:
            async with asyncio.timeout(3):
                await self._close_session()
        except TimeoutError:
            logger.warning("document gate cleanup timed out target=%s", self.root_target_id)

    async def _close_session(self) -> None:
        try:
            await self.session.send("Fetch.disable")
        except Exception:
            pass
        if self.root_target_id is not None:
            await self.browser_cdp.unregister(self.root_target_id)
        if self._tasks:
            await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        try:
            await self.session.detach()
        except Exception:
            pass


@dataclass
class _MaintenancePage:
    lease: Any
    page: Any
    gate: _DocumentNavigationGate
    profile_id: str
    identity_id: str
    site_id: str
    challenge_url: str | None = None
    navigation_state: str = "PENDING"
    navigation_error: str = ""
    navigation_task: asyncio.Task[None] | None = None


class MaintenanceOpenError(RuntimeError):
    """Safe stage-specific failure; a website navigation error is not an open failure."""

    def __init__(self, stage: str) -> None:
        self.stage = stage
        super().__init__(f"maintenance_open_failed:{stage}")


class _BrowserContentNotReady(RuntimeError):
    """The document arrived, but the expected publisher content did not."""


def retained_entry(pages, identity_id, instance_id, target_id, preferred):
    """Logical Task IDs may change; physical identity/instance/target never may."""
    keys = [preferred, *(key for key in pages if key != preferred)]
    for key in keys:
        value = pages.get(key)
        if value and (value.identity_id, value.lease.provenance.instance_id, value.gate.root_target_id) == (
            identity_id, instance_id, target_id
        ):
            return key, value
    return preferred, None


def _verification_document(html, url, status, headers, resolved, request, *, recipe_result=None, inspection=None):
    """Classify the current document, not only legacy title/text WAF signatures."""
    from .challenge_detection import assess
    from .verification import validate_capture, validate_crawler_capture

    # Access classification needs DOM/access evidence. Keep expensive generic
    # body extraction in the final body validator, once per accepted capture.
    info = inspection or inspect_html(html, url, "", generic_extraction=resolved.site_id not in {
        "barrons", "investing", "investorshub",
        "businesswire", "prnewswire", "newsfile",
    })
    legacy_blocked = info.access_reason == "challenge_required"
    sample = assess(html, status=status, headers=headers, policy=resolved.challenge, blocked=legacy_blocked)
    if sample.kind == "NONE":
        return False
    if not legacy_blocked:
        capture = RuntimeResponse(status, url, headers or {}, body=html, recipe_result=recipe_result)
        try:
            if request.purpose is SitePurpose.BODY:
                # The DOM can be newer than its initial HTTP challenge response.
                # This is an explicit DOM proof, not a fabricated HTTP 200.
                capture.status_code = 0
                if validate_capture(capture, resolved, observed_document=True).body in {"FULL", "SHORT_FULL"}:
                    return False
            else:
                scope = str(resolved.match_evidence.get("scope_id") or request.origin_scope_id or "")
                if scope.startswith("source:") and validate_crawler_capture(scope.removeprefix("source:"), capture, request):
                    return False
        except (RuntimeError, ValueError, KeyError, TypeError, AttributeError):
            pass  # Missing business proof cannot turn vendor metadata into normal content.
    return True


class SiteAccessRuntime:
    def __init__(
        self,
        repository: SiteStrategyRepository,
        resolver: SiteResolver,
        *,
        profile_root: str | Path,
        browser_headless: bool = True,
        browser_channel: str | None = None,
        browser_max_processes: int = 4,
        browser_max_pages: int = 4,
        browser_idle_seconds: float = 43_200,
        safety_path: str | Path | None = None,
        supervisor_socket: str | Path | None = None,
        controller_id: str = "site-access",
    ) -> None:
        self.repository = repository
        self.resolver = resolver
        from .challenge_evidence import EvidenceStore

        self.evidence_store = EvidenceStore(Path(profile_root).parent / "challenge-evidence")
        self.browser_pool = PersistentBrowserPool(
            Path(profile_root),
            headless=browser_headless,
            channel=browser_channel,
            max_processes=browser_max_processes,
            max_pages=browser_max_pages,
            idle_seconds=browser_idle_seconds,
            safety_path=Path(safety_path) if safety_path else None,
        )
        from .external_runtime import ExternalChromeRuntime
        from .managed_runtime import ManagedPlaywrightRuntime
        from .supervisor_client import ChromeSupervisorClient

        managed = ManagedPlaywrightRuntime(self.browser_pool, repository)
        external = (
            ExternalChromeRuntime(
                ChromeSupervisorClient(supervisor_socket, owner_id=controller_id),
                max_pages=browser_max_pages,
                safety_path=str(safety_path) if safety_path else None,
            )
            if supervisor_socket
            else None
        )
        relay_target = Path(supervisor_socket).parent / "vnc-target" if supervisor_socket else None
        self.browser_runtimes = BrowserRuntimeManager(
            managed,
            external,
            relay_target_path=relay_target,
            max_pages=browser_max_pages,
        )
        self._http_sessions: dict[tuple[str, str], Any] = {}
        self._maintenance_pages: dict[str, _MaintenancePage] = {}
        from .fetch_anchors import FetchAnchors
        self.fetch_anchors = FetchAnchors()
        self.browser_runtimes.release_idle_body = self.fetch_anchors.release_idle_body
        self.browser_pool.release_idle_body = self.fetch_anchors.release_idle_body
        self._listing_urls = {}
        from .targets import TargetOwner

        self.target_owner = TargetOwner(repository)
        self.browser_pool.target_owner = self.target_owner
        if external is not None:
            external.target_owner = self.target_owner

    async def close(self) -> None:
        await self.fetch_anchors.close()
        for token, maintained in list(self._maintenance_pages.items()):
            pending = getattr(self, "_ownership_transfers", set())
            if pending:
                await asyncio.wait(tuple(pending), timeout=2.5)
            self._maintenance_pages.pop(token, None)
            await self._finish_maintenance_navigation(maintained)
            await maintained.gate.close()
            abandon = getattr(maintained.lease, "abandon", None)
            if abandon is not None:
                await abandon()
            else:
                await maintained.lease.__aexit__(None, None, None)
        sessions = list(self._http_sessions.values())
        self._http_sessions.clear()
        for session in sessions:
            closed = session.close()
            if inspect.isawaitable(closed):
                await closed
        if getattr(self,"_publisher_http_clients",None) is not None:
            await self._publisher_http_clients.close()
        await self.browser_runtimes.close()

    async def execute(
        self,
        request: AccessRequest,
        resolved: ResolvedSite,
        combination: AccessCombination,
        profile: BrowserProfile,
        egress: ProxyEgress,
    ) -> RuntimeResponse:
        if request.mode is AccessMode.HTTP_PUBLIC:
            return await self._http(request, resolved, combination, egress)
        identity = (await registry_io(self._identity, combination, profile, egress))
        return await self._browser(request, resolved, identity, egress)

    def _identity(
        self,
        combination: AccessCombination,
        profile: BrowserProfile,
        egress: ProxyEgress,
    ) -> BrowserIdentitySpec:
        identity_id = combination.identity_id or profile.profile_id
        identity = self.repository.get_identity(identity_id)
        if identity is not None:
            if identity.profile_id != profile.profile_id or identity.egress_id != egress.egress_id:
                raise RuntimeError("combination_identity_binding_mismatch")
            return identity
        # Compatibility is read-only: the migration should normally have materialized this.
        return BrowserIdentitySpec(
            identity_id=identity_id,
            revision=1,
            runtime_kind=BrowserRuntimeKind.MANAGED_PLAYWRIGHT,
            profile_id=profile.profile_id,
            egress_id=egress.egress_id,
            environment=profile.environment,
        )

    async def _http(
        self,
        request: AccessRequest,
        resolved: ResolvedSite,
        combination: AccessCombination,
        egress: ProxyEgress,
    ) -> RuntimeResponse:
        del combination
        await public_url(request.url, trusted_proxy_dns=True)
        from doxagent.message_bus_v2.publisher_http import PublisherClients
        publisher=urlsplit(request.parameters.get("publisher_url") or request.url).hostname or ""
        key=(publisher.removeprefix("www."),egress.egress_id)
        clients=getattr(self,"_publisher_http_clients",None)
        if clients is None:
            self._publisher_http_clients=clients=PublisherClients()
        kwargs: Any = {
            "headers": {"Accept":"text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                        "Accept-Language":"en-US,en;q=0.9",**request.allowed_headers},
            "allow_redirects":False,"proxy":egress.endpoint}
        if (resolved.site_id == "digitimes" and request.purpose is SitePurpose.CRAWLER
                and urlsplit(request.url).path.rstrip("/") == "/topic/semiconductors"):
            # Public listing: compression can return a denial page, and replaying
            # its anonymous PHP/session cookies produces repeatable HTTP 500s.
            # Keep pooled connections, without retaining those response cookies.
            kwargs["headers"]["Accept-Encoding"] = "identity"
            kwargs["discard_cookies"] = True
        if "query" in request.parameters:kwargs["params"]=request.parameters["query"]
        if "json" in request.parameters:kwargs["json"]=request.parameters["json"]
        data=bytearray();oversized=False
        def receive(chunk):
            nonlocal oversized
            if len(data)+len(chunk)>request.max_response_bytes:
                oversized=True;return 0
            data.extend(chunk);return len(chunk)
        kwargs["content_callback"]=receive
        from doxagent.message_bus_v2.scheduler import POLL_TIMINGS
        http_timings = {}
        timing_token = POLL_TIMINGS.set(http_timings)
        try:
            injected=self._http_sessions.get((resolved.runtime_key,egress.egress_id))
            if injected is not None:
                response=await injected.request(request.method,request.url,**kwargs)
            else:
                response=await clients.request(key,request.method,request.url,
                    role="site_body" if request.purpose is SitePurpose.BODY else "site_crawler",
                    timeout=min(8,request.remaining_budget_ms/1000,(request.execution_budget_ms or request.remaining_budget_ms)/1000),**kwargs)
        except Exception:
            if oversized:return RuntimeResponse(0,request.url,{},reason="response_too_large")
            raise
        finally:
            POLL_TIMINGS.reset(timing_token)
        raw=bytes(data) if data else bytes(response.content)
        if oversized or len(raw)>request.max_response_bytes:
            return RuntimeResponse(0,request.url,{},reason="response_too_large")
        sent_at=getattr(response,"bus_sent_at",None)
        requested_epoch_ms=int(datetime.fromisoformat(sent_at).timestamp()*1000) if sent_at else None
        headers = {str(key).lower(): str(value) for key, value in response.headers.items()}
        status = int(response.status_code)
        final_url = str(response.url)
        redirect = (
            urljoin(final_url, headers["location"])
            if 300 <= status < 400 and headers.get("location")
            else None
        )
        return RuntimeResponse(
            status,
            final_url,
            _filtered_headers(headers),
            raw.decode(response.encoding or "utf-8", errors="replace"),
            redirect_url=redirect,
            retry_after_seconds=_retry_after(headers.get("retry-after")),
            stage_timings={**http_timings, **({"request_started_epoch_ms": requested_epoch_ms} if requested_epoch_ms else {}),
                           "headers_received_epoch_ms": int(time.time() * 1000),
                           "capture_acquired_epoch_ms": int(time.time() * 1000)},
        )

    async def _browser(
        self, request, resolved, identity, egress,
    ) -> RuntimeResponse:
        if request.execution_budget_ms is not None:
            request = request.model_copy(update={"remaining_budget_ms":min(request.remaining_budget_ms,request.execution_budget_ms)})
        timings = {}
        token = _BROWSER_TIMINGS.set(timings)
        started = time.monotonic()
        try:
            result = await self._browser_impl(request, resolved, identity, egress)
            result.stage_timings.update(timings)
            result.stage_timings["browser_runtime_ms"] = int((time.monotonic()-started)*1000)
            return result
        finally:
            _BROWSER_TIMINGS.reset(token)

    def _remember_listing_url(self, key, url):
        self._listing_urls[key] = url
        if len(self._listing_urls) > 128:
            self._listing_urls.pop(next(iter(self._listing_urls)))

    async def _browser_impl(
        self,
        request: AccessRequest,
        resolved: ResolvedSite,
        identity: BrowserIdentitySpec,
        egress: ProxyEgress,
    ) -> RuntimeResponse:
        if request.purpose is SitePurpose.LOGIN or any(
            key.startswith(("_maintenance", "_recovery")) for key in request.recipe_parameters
        ):
            await self.fetch_anchors.close(identity.identity_id)
        await public_url(request.url, trusted_proxy_dns=True)
        deadline = time.monotonic() + request.remaining_budget_ms / 1000
        lease_started = time.monotonic()
        anchor_eligible = (
            (
                request.recipe_ref in {"builtin:barrons_ticker@1", "builtin:yahoo_latest_news@1",'builtin:reuters_search@1'}
                or resolved.site_id in {"investorshub", "investing"}
            )
            and request.purpose is SitePurpose.CRAWLER
            and not any(
                k.startswith("_maintenance") or k.startswith("_recovery")
                for k in request.recipe_parameters
            )
        )
        body_anchor = (request.purpose is SitePurpose.BODY
                       and resolved.site_id in {"barrons", "investorshub", "newsfile", "prnewswire"}
                       and not any(k.startswith(("_maintenance", "_recovery")) for k in request.recipe_parameters))
        anchor_eligible = anchor_eligible or body_anchor
        anchor = await self.fetch_anchors.take(identity, egress, purpose=request.purpose.value, site_id=resolved.site_id, strategy_revision=resolved.strategy_revision) if anchor_eligible else None
        listing_key = (identity.identity_id, identity.revision, egress.egress_id, request.url)
        lease = anchor.lease if anchor else await self.browser_runtimes.page(identity, egress, deadline=deadline)
        _BROWSER_TIMINGS.get()["page_acquire_ms"] = int((time.monotonic()-lease_started)*1000)
        _BROWSER_TIMINGS.get()["fetch_anchor_reused"] = int(anchor is not None)
        _BROWSER_TIMINGS.get()['fetch_anchor_thawed'] = int(bool(anchor and anchor.thawed))
        current_runtime = (await registry_io(self.repository.get_identity_runtime, identity.identity_id))
        if (
            current_runtime.instance_id != lease.provenance.instance_id
            or current_runtime.operational_state is not IdentityOperationalState.AVAILABLE
        ):
            try:
                (await registry_io(self.repository.save_identity_runtime,
                    current_runtime.model_copy(
                        update={
                            "operational_state": IdentityOperationalState.AVAILABLE,
                            "instance_id": lease.provenance.instance_id,
                            "generation": current_runtime.generation + 1,
                            "diagnostic": None,
                        }
                    ),
                    expected_generation=current_runtime.generation,
                ))
            except RuntimeError:
                pass
        page = anchor.page if anchor else await lease.__aenter__()
        if resolved.site_id == "reuters":
            from .reuters_storage import prepare_reuters_storage
            await prepare_reuters_storage(page)
        gate = anchor.gate if anchor else _DocumentNavigationGate(page, self.resolver, resolved, lease.browser_cdp)
        if hasattr(lease, "on_closed"):
            lease.on_closed = gate.close
        interval = request.recipe_parameters.get("_poll_interval_seconds", 0)
        if isinstance(interval, (float, int)) and interval > 0:
            page._doxagent_idle_seconds = max(90, min(900, interval * 1.25))
        retained = False
        keep_anchor = False
        response = anchor.response if anchor else None
        native_document = None
        command_timings = _BROWSER_TIMINGS.get()
        tracked_requests = {}
        reuters_navigations = []
        reuters_search_seen = False

        def observe_request(value):
            nonlocal reuters_search_seen
            try:
                from doxagent.message_bus_v2.yahoo_graphql import is_ticker_request
                from doxagent.message_bus_v2.reuters_sources import is_reuters_search_request
                reuters_search = (request.recipe_ref == 'builtin:reuters_search@1' and is_reuters_search_request(
                    value.url,str(request.recipe_parameters.get('query','')),int(request.recipe_parameters.get('offset',0))))

                if (
                    (value.is_navigation_request() and value.frame == page.main_frame)
                    or (resolved.site_id == "barrons" and "/market-data/api/news?" in value.url)
                    or (
                        (
                            request.recipe_parameters.get("timestamp_only")
                            or request.recipe_ref == "builtin:yahoo_latest_news@1"
                        )
                        and urlsplit(value.url).hostname == "finance.yahoo.com"
                        and (
                            urlsplit(value.url).path.endswith(".html")
                            or urlsplit(value.url).path.startswith('/m/')
                            or "/latest-news" in value.url
                            or "/xhr/ncp" in value.url
                        )
                    )
                    or (request.recipe_ref == 'builtin:yahoo_latest_news@1'
                        and is_ticker_request(value, str(request.recipe_parameters.get('ticker', ''))))
                    or reuters_search
                    or (anchor_eligible and (value.url == request.url or (
                        resolved.site_id == 'investorshub' and urlsplit(value.url).hostname == 'investorshub.advfn.com'
                        and urlsplit(value.url).path.rstrip('/').split('/')[-1] == 'news'
                        and urlsplit(value.url).path.rstrip('/').split('/')[-2].rsplit('-', 1)[-1].upper() == str(request.recipe_parameters.get('ticker', '')).upper())))
                ):
                    at = int(time.time()*1000)
                    index = len(tracked_requests)
                    tracked_requests[id(value)] = index
                    if resolved.site_id == 'reuters':
                        if reuters_search:
                            reuters_search_seen = True
                            for prior in reuters_navigations:
                                command_timings[f'request_{prior}_auxiliary'] = 1
                        elif value.is_navigation_request():
                            reuters_navigations.append(index)
                            if reuters_search_seen:
                                command_timings[f'request_{index}_auxiliary'] = 1
                    if resolved.site_id == 'yahoo_finance' and (urlsplit(value.url).path.endswith('.html') or urlsplit(value.url).path.startswith('/m/')):
                        command_timings[f'request_{index}_auxiliary'] = 1
                    command_timings[f'request_{index}_started_epoch_ms'] = at
                    command_timings.setdefault("request_started_epoch_ms", at)
            except Exception:
                pass

        if hasattr(page, "on"):
            page.on("request", observe_request)

        def observe_finished(value):
            if id(value) in tracked_requests:
                command_timings[f'request_{tracked_requests[id(value)]}_body_epoch_ms'] = int(time.time()*1000)

        if hasattr(page,'on'):
            page.on('requestfinished',observe_finished)
        native_investing = (
            resolved.site_id == "investing" and lease.browser_cdp is not None
            and hasattr(page, "on")
        )
        observed_response = None

        def observe_response(value):
            nonlocal observed_response
            try:
                if id(value.request) in tracked_requests:
                    index = tracked_requests[id(value.request)]
                    command_timings[f'request_{index}_headers_epoch_ms'] = int(time.time()*1000)
                    command_timings[f'request_{index}_status_code'] = value.status
                if value.request.is_navigation_request() and value.frame == page.main_frame:
                    observed_response = value
                    command_timings.setdefault("headers_received_epoch_ms",int(time.time()*1000))
                elif resolved.site_id == "barrons" and "/market-data/api/news?" in value.url:
                    command_timings.setdefault("headers_received_epoch_ms",int(time.time()*1000))
            except Exception:
                pass  # A detached resource is not proof of a new main document.

        if hasattr(page,"on"):
            page.on("response", observe_response)

        async def recipe_capture(rows, metadata=None):
            nonlocal retained
            if gate.blocked:
                return RuntimeResponse(
                    0,
                    request.url,
                    {},
                    redirect_url=gate.blocked[0],
                    reason="cross_site_navigation",
                    provenance=lease.provenance,
                )
            if rows:
                # Valid recipe rows are the consumed payload. Do not download and
                # parse an ad-heavy full DOM a second time merely for diagnostics.
                return RuntimeResponse(200,page.url,{},body="",provenance=lease.provenance,
                    recipe_result={"rows":rows,**({"metadata":metadata} if metadata else {})})
            html = await page.content()
            if _verification_document(html, page.url, 200, {}, resolved, request,
                                      recipe_result={"rows": rows}):
                page._doxagent_challenge_html = html
                token = None
                if (not request.recipe_parameters.get("_public_ephemeral") and (not request.recipe_parameters.get("_maintenance_canary")
                        or request.recipe_parameters.get("_retain_recovery_probe"))):
                    token = await self._retain_challenge(
                        lease, page, gate, identity, resolved, request
                    )
                    retained = True
                return RuntimeResponse(
                    200,
                    page.url,
                    {},
                    body=html,
                    provenance=lease.provenance,
                    challenge_token=token,
                    recovery_id=getattr(page, "_doxagent_recovery_id", None),
                    assessment=getattr(page, "_doxagent_assessment", None),
                    challenge_target_id=getattr(
                        page, "_doxagent_original_target_id", gate.root_target_id
                    ),
                )
            return RuntimeResponse(
                200,
                page.url,
                {},
                body="",
                recipe_result={"rows": rows, **({"metadata": metadata} if metadata else {})},
                provenance=lease.provenance,
            )

        try:
            try:
                async with asyncio.timeout_at(deadline if request.execution_budget_ms is not None else None):
                    if not anchor:
                        await gate.start()
                    if (
                        anchor
                        and request.purpose is SitePurpose.CRAWLER
                        and not request.recipe_parameters.get("timestamp_only")
                        and (resolved.site_id in {'investorshub','investing'} or request.recipe_ref == 'builtin:yahoo_latest_news@1')
                    ):
                        from .origin_listing import fetch, valid_market, yahoo_rows

                        fetch_url = self._listing_urls.get(listing_key, request.url)
                        command_timings['canonical_listing_direct'] = int(fetch_url != request.url)
                        fetched = await fetch(
                            page,
                            fetch_url,
                            budget_ms=max(1, min(8000, int((deadline - time.monotonic()) * 1000))),
                            max_bytes=request.max_response_bytes,
                        )
                        if fetched is None:
                            command_timings['origin_fetch_failed'] = 1
                        if (
                            fetched is not None
                            and fetched["status"] == 200
                            and urlsplit(fetched['url']).netloc == urlsplit(request.url).netloc
                            and (resolved.site_id in {'investorshub','investing'} or fetched['url'] == request.url)
                            and not inspect_html(
                                fetched["text"], fetched["url"], "", generic_extraction=False
                            ).access_reason
                        ):
                            result = None
                            if resolved.site_id in {"investorshub", "investing"} and valid_market(
                                fetched["text"],
                                fetched['url'],
                                resolved.site_id,
                                request.recipe_parameters.get("ticker"),
                            ):
                                if resolved.site_id == 'investorshub':
                                    self._remember_listing_url(listing_key, fetched['url'])
                                result = RuntimeResponse(
                                    200,
                                    fetched['url'],
                                    _filtered_headers(fetched["headers"]),
                                    body=fetched["text"],
                                    provenance=lease.provenance,
                                )
                            elif request.recipe_ref == "builtin:yahoo_latest_news@1":
                                try:
                                    from email.utils import parsedate_to_datetime

                                    listing_date = fetched['headers'].get('date')
                                    observed_at = parsedate_to_datetime(listing_date) if listing_date else None
                                    rows, metadata = await yahoo_rows(page, fetched['text'], str(request.recipe_parameters['ticker']), request.recipe_parameters, observed_at=observed_at)
                                except ValueError:
                                    rows, metadata = None, None
                                result = RuntimeResponse(
                                    200,
                                    request.url,
                                    {},
                                    body="",
                                    recipe_result={
                                        "rows": rows,
                                        "metadata": {**metadata, "capture_method": "origin_fetch"},
                                    },
                                    provenance=lease.provenance,
                                ) if rows is not None else None
                            if result is not None:
                                from .fetch_anchors import FetchAnchor

                                keep_anchor = self.fetch_anchors.put(
                                    identity,
                                    FetchAnchor(
                                        lease,
                                        page,
                                        gate,
                                        response,
                                        identity.revision,
                                        egress.egress_id,
                                        anchor.created_at,
                                    ),
                                )
                                return result
                        # A real refusal or changed contract takes the normal navigation/recovery path.
                        # Reusing an origin never means reusing its previous ticker result.
                        anchor = None
                    if native_investing and gate.root_target_id and request.purpose is not SitePurpose.CRAWLER:
                        # Healthy listing capture does not need foreground ownership.
                        # BODY and the challenge recovery flow retain native activation.
                        await self._focus_maintenance_target(lease.browser_cdp, gate.root_target_id)
                    if request.mode is AccessMode.BROWSER_FETCH and request.purpose is SitePurpose.BODY and not request.recipe_ref:
                        parsed = urlsplit(request.url)
                        await page.goto(f"{parsed.scheme}://{parsed.netloc}/",wait_until="commit",
                            timeout=max(1,min(3000,int((deadline-time.monotonic())*1000))))
                        fetched = await page.evaluate("""async ({url,budget,maxBytes}) => {
                          const controller=new AbortController();
                          const timer=setTimeout(()=>controller.abort(),budget);
                          try {
                            const r=await fetch(url,{credentials:'include',signal:controller.signal});
                            const text=await r.text();
                            if(new TextEncoder().encode(text).length>maxBytes)throw new Error('response_too_large');
                            return {status:r.status,url:r.url,headers:Object.fromEntries(r.headers),text};
                          } finally {clearTimeout(timer);}
                        }""",{"url":request.url,"budget":max(1,int((deadline-time.monotonic())*1000)),
                               "maxBytes":request.max_response_bytes})
                        if gate.blocked or not await gate._allowed(fetched["url"]):
                            return RuntimeResponse(0,request.url,{},redirect_url=fetched["url"],
                                reason="cross_site_navigation",provenance=lease.provenance)
                        return RuntimeResponse(fetched["status"],fetched["url"],_filtered_headers(fetched["headers"]),
                            fetched["text"],provenance=lease.provenance)
                    if request.recipe_ref == "builtin:yahoo_latest_news@1":
                        if request.recipe_parameters.get('timestamp_only'):
                            from doxagent.message_bus_v2.yahoo_sources import (
                                capture_timestamp_rows,
                                page_http_failure,
                            )
                            if not anchor or page.url != request.url:
                                response = await page.goto(request.url,wait_until='commit',
                                                           timeout=min(request.remaining_budget_ms,10000))
                                if response is not None and response.status>=400:
                                    raise page_http_failure(response.status,response.headers,phase='timestamp_navigation',url=page.url)
                            html = await page.content()
                            if _verification_document(html,page.url,200,{},resolved,request):
                                return await recipe_capture([])
                            rows, metadata = await capture_timestamp_rows(page,
                                str(request.recipe_parameters['ticker']),
                                request.recipe_parameters.get('pending_rows',[]),
                                known_dates=request.recipe_parameters.get('known_dates',{}),
                                probe_offset=request.recipe_parameters.get('probe_offset',0))
                            result = await recipe_capture(rows,metadata)
                            if result.recipe_result is not None and not retained:
                                from .fetch_anchors import FetchAnchor
                                keep_anchor = self.fetch_anchors.put(identity,FetchAnchor(lease,page,gate,
                                    response,identity.revision,egress.egress_id,
                                    anchor.created_at if anchor else time.monotonic()))
                                result.final_url = request.url
                            return result
                        rows, metadata = await capture_latest_news(
                            page,
                            str(request.recipe_parameters["ticker"]),
                            timeout_seconds=int(request.recipe_parameters.get("timeout_seconds", 20)),
                            snippet_count=int(request.recipe_parameters.get("snippet_count", 20)),
                            known_dates=request.recipe_parameters.get("known_dates", {}),
                            pending_rows=request.recipe_parameters.get("pending_rows", []),
                            probe_offset=request.recipe_parameters.get("probe_offset", 0),
                            max_probes=int(request.recipe_parameters.get('max_probes',3)),
                            allow_relative=request.recipe_parameters.get('allow_relative', True),
                        )
                        result = await recipe_capture(rows, metadata)
                        if result.recipe_result is not None and not retained:
                            from .fetch_anchors import FetchAnchor

                            keep_anchor = self.fetch_anchors.put(
                                identity,
                                FetchAnchor(
                                    lease,
                                    page,
                                    gate,
                                    response,
                                    identity.revision,
                                    egress.egress_id,
                                    anchor.created_at if anchor else time.monotonic(),
                                ),
                            )
                        return result
                    if request.recipe_ref == "builtin:reuters_search@1":
                        rows = await capture_reuters_search(
                            page,
                            str(request.recipe_parameters["query"]),
                            int(request.recipe_parameters.get("offset", 0)),
                        )
                        from doxagent.message_bus_v2.reuters_sources import mark_consumed_search
                        mark_consumed_search(page,tracked_requests,command_timings)
                        result=await recipe_capture(rows)
                        if anchor_eligible and not retained and result.recipe_result is not None:
                            from .fetch_anchors import FetchAnchor
                            keep_anchor=self.fetch_anchors.put(identity,FetchAnchor(lease,page,gate,response,
                                identity.revision,egress.egress_id,
                                anchor.created_at if anchor else time.monotonic()),freeze=False,limit=1)
                        return result
                    navigation_started = time.monotonic()
                    if request.purpose is SitePurpose.BODY:
                        # A cancelled navigation must never rescue the anchor's old article.
                        response = None
                    response = response if anchor and request.purpose is SitePurpose.CRAWLER else await page.goto(
                        request.url,
                        # These ad-heavy publishers can keep DOMContentLoaded pending
                        # after the actual news document has arrived. Wait for the
                        # content we consume instead, without aborting any resources.
                        wait_until=(
                            "commit"
                            if request.purpose is SitePurpose.BODY or resolved.site_id in {"investorshub", "investing", "reuters", "barrons"}
                            or request.recipe_ref == "builtin:barrons_ticker@1"
                            or resolved.body.ref == "builtin:bloomberg@1"
                            else "domcontentloaded"
                        ),
                        timeout=min(request.remaining_budget_ms, 20_000),
                    )
                    _BROWSER_TIMINGS.get()["navigation_ms"] = int((time.monotonic()-navigation_started)*1000)
                    _BROWSER_TIMINGS.get()["fetch_anchor_reused"] = int(anchor is not None)
                    page._doxagent_challenge_status = response.status if response else 0
                    page._doxagent_challenge_headers = getattr(response, "headers", {})
                    if response is not None and response.status == 403 and not native_investing:
                        # A suspected main-document denial is not a CAPTCHA verdict.
                        # Capture before a native redirect can erase its visual scene.
                        await self._capture_challenge_evidence(
                            lease, page, gate, identity, resolved, request, "", phase="first",
                        )
                    if gate.blocked:
                        return RuntimeResponse(
                            0,
                            request.url,
                            {},
                            redirect_url=gate.blocked[0],
                            reason="cross_site_navigation",
                            provenance=lease.provenance,
                        )
                    if (
                        resolved.site_id in {"reuters", "investing", "barrons"}
                        or request.recipe_ref == "builtin:barrons_ticker@1"
                    ) and not native_investing:
                        # commit may precede the challenge document's DOM. Capture
                        # a complete error document before classifying it.
                        if response is not None and response.status in {401, 403}:
                            await page.wait_for_load_state("domcontentloaded", timeout=8_000)
                        response = await wait_for_native_document_redirect(page, response)
                    status = response.status if response is not None else 200
                    if resolved.site_id == 'investing' and status == 429:
                        # A witnessed rate-limit response belongs to the existing
                        # cooldown scheduler, not a 25s native-document grace wait
                        # while this normal crawler owns scarce business slots.
                        headers = await response.all_headers()
                        return RuntimeResponse(429, response.url, headers,
                            retry_after_seconds=_retry_after(headers.get('retry-after')),
                            provenance=lease.provenance)
                    if (
                        resolved.site_id == "investing"
                        and lease.browser_cdp is not None
                        and gate.root_target_id
                    ):
                        from .investing_document import capture_document, capture_listing
                        capture_options = dict(
                            timeout=max(.001,min(30,deadline-time.monotonic()-2)),
                            body_parameters=resolved.body.parameters,
                            on_challenge=lambda html, url: self._capture_challenge_evidence(
                                lease, page, gate, identity, resolved, request, html,
                                phase="first", url=url,
                            ),
                        )
                        if request.purpose is SitePurpose.CRAWLER:
                            native_document = await capture_listing(page,observed_response or response,
                                lease.browser_cdp,gate.root_target_id,request.url,
                                request.recipe_parameters.get('ticker'),max_bytes=request.max_response_bytes,
                                **capture_options)
                        else:
                            native_document = await capture_document(lease.browser_cdp,gate.root_target_id,
                                                                      request.url,timings=command_timings,**capture_options)
                        if (
                            observed_response is not None
                            and 200 <= observed_response.status < 300
                            and observed_response.url == native_document[1]
                        ):
                            # Only a witnessed same-frame navigation can replace a
                            # bootstrap 403; a normal-looking DOM never invents 200.
                            response = observed_response
                            status = response.status
                        if gate.blocked or urlsplit(native_document[1]).hostname not in {
                            "investing.com", "www.investing.com", "in.investing.com", "uk.investing.com", "ca.investing.com", "ng.investing.com"
                        }:
                            return RuntimeResponse(
                                0, request.url, {}, redirect_url=native_document[1],
                                reason="cross_site_navigation", provenance=lease.provenance,
                            )
                    if request.purpose is SitePurpose.BODY and resolved.body.ref == "builtin:bloomberg@1":
                        from .bloomberg_document import capture_document

                        native_document = await capture_document(
                            page, timeout=max(.001, min(15, deadline-time.monotonic()-2))
                        )
                        if (observed_response is not None
                                and 200 <= observed_response.status < 300
                                and observed_response.url == native_document[1]):
                            response = observed_response
                            status = response.status
                    headers = await response.all_headers() if response is not None else {}
                    if resolved.site_id == "reuters" and status == 200:
                        await page.wait_for_function(
                            r"""() => Boolean(
                              [...document.querySelectorAll(
                                '[data-testid="ArticleBody"], [itemprop="articleBody"], article')]
                                .some(node => (node.textContent || '').trim().length > 200)
                              || document.querySelector('iframe[src*="captcha-delivery.com"]')
                              || /verify you are human|enable js|access is temporarily restricted/i
                                .test(document.body?.innerText || '')
                              || /(?:sign|log)\s*in\s+to\s+(?:continue|read)/i
                                .test(document.body?.innerText || '')
                            )""",
                            polling=250,
                            timeout=min(request.remaining_budget_ms, 12_000),
                        )
                    # BODY's readiness loop handles navigation replacement. An
                    # eager content() here races Newsfile's 202 -> 200 redirect
                    # before that loop can observe the new main document.
                    initial_html = (native_document[0] if native_document else ""
                                    if request.purpose is SitePurpose.BODY
                                    and status in {200, 202}
                                    and resolved.site_id != "barrons"
                                    and not request.recipe_parameters.get("expand")
                                    else await page.content())
                    if native_document and request.purpose.value == "CRAWLER":
                        snapshot = inspect_html(
                            initial_html, native_document[1], "", generic_extraction=False
                        )
                        if not snapshot.access_reason and snapshot.page_kind != "listing":
                            from .investing_document import response_listing

                            complete = await response_listing(
                                response, native_document[1],
                                str(request.recipe_parameters.get("ticker") or ""),
                                timeout=max(.001, min(3, deadline - time.monotonic())),
                                max_bytes=request.max_response_bytes,
                            )
                            if complete:
                                logger.info(
                                    "investing completed-response listing proof operation=%s",
                                    request.operation_id,
                                )
                                native_document = (complete, native_document[1])
                                initial_html = complete
                    body_ready = False
                    visible_barrons = (
                        resolved.site_id == "barrons"
                        and urlsplit(request.url).path.startswith(("/articles/", "/press-release/"))
                    )
                    if request.purpose is SitePurpose.BODY and not native_document and not request.recipe_parameters.get('expand') and not visible_barrons:
                        initial_html, response = await self._body_ready_document(
                            page, response, lambda: observed_response, resolved, request, deadline)
                        if gate.blocked:
                            return RuntimeResponse(0,request.url,{},redirect_url=gate.blocked[0],
                                reason='cross_site_navigation',provenance=lease.provenance)
                        if response is not None:
                            status = response.status
                            headers = await response.all_headers()
                        from .verification import validate_capture
                        body_ready = len(initial_html.encode("utf-8")) <= request.max_response_bytes and status == 200 and validate_capture(RuntimeResponse(status,page.url,{},body=initial_html),resolved).body in {'FULL','SHORT_FULL'}
                    initial_challenge = _verification_document(initial_html, page.url, status, headers, resolved, request)
                    if (
                        not initial_challenge
                        and status == 200
                        and resolved.site_id in {"investorshub", "investing"}
                        and native_document is None
                    ):
                        path = urlsplit(request.url).path.rstrip("/")
                        listing = (
                            request.purpose.value == "CRAWLER"
                            or (
                                resolved.site_id == "investing"
                                and path.startswith("/equities/")
                                and path.endswith("-news")
                            )
                            or (
                                resolved.site_id == "investorshub"
                                and path.startswith("/stock-market/")
                                and path.endswith("/news")
                            )
                        )
                        if listing:
                            if (resolved.site_id == "investorshub"
                                    and urlsplit(page.url).path.startswith('/secure/')):
                                # A wrong exchange/symbol redirects here. Do not hold
                                # a shared browser slot waiting for news on a form.
                                raise _BrowserContentNotReady('investorshub_listing_redirected_to_registration')
                            selector = (
                                ".quote-news-item"
                                if resolved.site_id == "investorshub"
                                else '[data-test="article-item"]'
                            )
                        else:
                            selector = (
                                "#news-content, #articleBody, .news-body, .news-content, "
                                ".entry-content, .news-details-post-02, "
                                "article, [itemprop=articleBody], "
                                'script[type="application/ld+json"]:has-text("articleBody")'
                                if resolved.site_id == "investorshub"
                                else '#article, [data-test="article-content"]'
                            )
                            if resolved.site_id == "investing" and urlsplit(
                                request.url
                            ).path.startswith("/news/pro/"):
                                # Pro uses a different template. Capture its actual
                                # document so quality/auth checks report a paywall,
                                # not a misleading normal-template selector timeout.
                                selector = "#articleTitle, #article-paywall"
                        try:
                            await page.locator(selector).first.wait_for(
                                state=(
                                    "attached"
                                    if resolved.site_id == "investorshub"
                                    else "visible"
                                ),
                                timeout=min(request.remaining_budget_ms, 15_000),
                            )
                        except Exception as exc:
                            if "timeout" not in type(exc).__name__.casefold():
                                raise
                            raise _BrowserContentNotReady("browser_content_not_ready") from exc
                    if (
                        request.recipe_ref == "builtin:barrons_ticker@1"
                        and not initial_challenge
                        and status == 200
                    ):
                        from doxagent.message_bus_v2.barrons_sources import capture_barrons_ticker_news

                        html = await capture_barrons_ticker_news(
                            page,
                            request.url,
                            timeout_seconds=max(0.001, min(12, deadline - time.monotonic())),
                            **({"channel":request.recipe_parameters["channel"]}
                               if "channel" in request.recipe_parameters else {}),
                        )
                        native_html = await page.content()
                        if (
                            inspect_html(
                                native_html, page.url, "", generic_extraction=False
                            ).access_reason
                            != "challenge_required"
                        ):
                            from .fetch_anchors import FetchAnchor
                            keep_anchor = anchor_eligible and self.fetch_anchors.put(identity,
                                FetchAnchor(lease,page,gate,response,identity.revision,egress.egress_id,
                                            anchor.created_at if anchor else time.monotonic()))
                            return RuntimeResponse(
                                int(status),
                                request.url,
                                _filtered_headers({str(k).lower(): str(v) for k, v in headers.items()}),
                                body=html,
                                provenance=lease.provenance,
                            )
                        initial_challenge = True
                    if request.recipe_parameters.get("expand") and not initial_challenge:
                        await _expand_article(page)
                    wait_selector = request.recipe_parameters.get("wait_selector")
                    if isinstance(wait_selector, str) and wait_selector and not initial_challenge and not body_ready:
                        await page.locator(wait_selector).first.wait_for(
                            state="visible", timeout=min(request.remaining_budget_ms, 10_000)
                        )
                    if (resolved.site_id == 'newsfile' and status == 202
                            and observed_response is not None
                            and observed_response.status == 200
                            and observed_response.url == page.url):
                        # AWS automatic verification navigates to a real 200 document.
                        # Keep the initial 202 in request timings, report the observed
                        # final response instead of carrying bootstrap headers forward.
                        response = observed_response
                        status = response.status
                        headers = await response.all_headers()
                    capture_started = time.monotonic()
                    if (
                        resolved.site_id == "barrons"
                        and request.purpose in {SitePurpose.BODY, SitePurpose.PROBE}
                        and urlsplit(request.url).path.startswith(("/articles/", "/press-release/"))
                        and status == 200
                        and not initial_challenge
                    ):
                        from .barrons_document import capture_document
                        html = await capture_document(page, timeout=max(.001,min(12,deadline-time.monotonic())))
                    else:
                        html = (native_document[0] if native_document else
                                initial_html if body_ready else await page.content())
                    command_timings["body_capture_ms"] = int((time.monotonic()-capture_started)*1000)
                    if len(html.encode("utf-8")) > request.max_response_bytes:
                        return RuntimeResponse(
                            0,
                            request.url,
                            {},
                            reason="response_too_large",
                            provenance=lease.provenance,
                        )
                    challenge = _verification_document(html, page.url, status, headers, resolved, request)
                    if challenge and request.recipe_parameters.get("_recovery_probe"):
                        html = await self._wait_automatic_document(lease, page, gate, resolved, html, deadline)
                        if not _verification_document(html, page.url, status, headers, resolved, request):
                            return RuntimeResponse(0, page.url, {}, body=html, provenance=lease.provenance,
                                                   reason="observed_document_after_verification")
                    if challenge:
                        page._doxagent_challenge_html = html
                        page._doxagent_challenge_status = status
                        page._doxagent_challenge_headers = headers
                        if request.recipe_parameters.get("_maintenance_canary"):
                            await self._capture_challenge_evidence(
                                lease, page, gate, identity, resolved, request, html,
                                phase="confirmed", url=page.url,
                            )
                    elif (
                        getattr(page, "_doxagent_evidence_first", False) and 200 <= status < 300
                        and inspect_html(html, page.url, "", generic_extraction=False).page_kind
                        in {"listing", "article", "quote"}
                    ):
                        await self._capture_challenge_evidence(
                            lease, page, gate, identity, resolved, request,
                            html, phase="cleared", url=page.url,
                        )
                    token = (
                        uuid4().hex
                        if (challenge and not request.recipe_parameters.get("_public_ephemeral") and (not request.recipe_parameters.get("_maintenance_canary")
                                           or request.recipe_parameters.get("_retain_recovery_probe")))
                        else None
                    )
                    if token is not None:
                        token = await self._retain_challenge(
                            lease, page, gate, identity, resolved, request
                        )
                        retained = True
                    if (
                        anchor_eligible
                        and not retained
                        and status == 200
                        and resolved.site_id in {"investorshub", "investing"}
                    ):
                        from .origin_listing import valid_market

                        if valid_market(
                            html,
                            native_document[1] if native_document else page.url,
                            resolved.site_id,
                            request.recipe_parameters.get("ticker"),
                        ):
                            if resolved.site_id == 'investorshub':
                                self._remember_listing_url(listing_key, native_document[1] if native_document else page.url)
                            from .fetch_anchors import FetchAnchor

                            keep_anchor = self.fetch_anchors.put(
                                identity,
                                FetchAnchor(
                                    lease,
                                    page,
                                    gate,
                                    response,
                                    identity.revision,
                                    egress.egress_id,
                                    anchor.created_at if anchor else time.monotonic(),
                                ),
                            )
                    if body_anchor and not retained and status == 200 and not challenge:
                        normal = inspect_html(html, page.url, "", strategy_ref=resolved.body.ref,
                                              strategy_parameters=dict(resolved.body.parameters), generic_extraction=False)
                        if normal.page_kind == "article" and not normal.access_reason:
                            from .fetch_anchors import FetchAnchor
                            keep_anchor = self.fetch_anchors.put(identity,
                                FetchAnchor(lease, page, gate, response, identity.revision,
                                            egress.egress_id, time.monotonic(), purpose="BODY"),
                                freeze=True, limit=min(4, identity.access.max_concurrency))
                    return RuntimeResponse(
                        int(status),
                        native_document[1] if native_document else page.url,
                        _filtered_headers({str(k).lower(): str(v) for k, v in headers.items()}),
                        body=html,
                        provenance=lease.provenance,
                        challenge_token=token,
                        challenge_target_id=getattr(
                            page, "_doxagent_original_target_id", gate.root_target_id
                        )
                        if challenge
                        else None,
                        recovery_id=getattr(page, "_doxagent_recovery_id", None),
                        assessment=getattr(page, "_doxagent_assessment", None),
                    )
            except Exception as exc:
                native_failure = getattr(exc, "native_search_failure", None)
                if native_failure:
                    logger.warning(
                        "native search failure site=%s identity=%s operation=%s evidence=%s",
                        resolved.site_id, identity.identity_id, request.operation_id,
                        json.dumps(native_failure, ensure_ascii=True, separators=(",", ":")),
                    )
                # A native redirect/late WAF document may replace the initial
                # commit while a recipe or content selector is still waiting.
                # Inspect before cleanup; do not retry/close a human challenge.
                if identity.runtime_kind in {
                    BrowserRuntimeKind.EXTERNAL_CHROME,
                    BrowserRuntimeKind.MANAGED_PLAYWRIGHT,
                }:
                    html = getattr(exc, "response_body", "")
                    if not html:
                        try:
                            async with asyncio.timeout(1):
                                html = await page.content()
                        except Exception:
                            html = ""
                    inspection = inspect_html(html, page.url, "") if html else None
                    if (request.recipe_ref == 'builtin:barrons_ticker@1'
                            and inspection and not gate.blocked
                            and callable(getattr(exc, 'keep_valid_quote', None))
                            and exc.keep_valid_quote(status=response.status if response is not None else 0,
                                                     url=page.url, access_reason=inspection.access_reason)):
                        # Preserve the already usable origin after a single API
                        # denial. The request still fails; no retry or successful
                        # list receipt is invented. A real document challenge,
                        # auth failure or 429 keeps the existing recovery path.
                        from .fetch_anchors import FetchAnchor
                        keep_anchor = anchor_eligible and self.fetch_anchors.put(identity,
                            FetchAnchor(lease, page, gate, response, identity.revision,
                                        egress.egress_id, anchor.created_at if anchor else time.monotonic()))
                    if (
                        request.purpose.value == "BODY"
                        and type(exc).__name__ == "TimeoutError"
                        and response is not None
                        and not gate.blocked
                        and 200 <= response.status < 300
                        and inspection
                        and inspection.page_kind == "article"
                        and inspection.access_reason != "challenge_required"
                    ):
                        from .verification import validate_capture

                        captured = RuntimeResponse(
                            response.status, page.url, {}, body=html, provenance=lease.provenance
                        )
                        if validate_capture(captured, resolved).body in {"FULL", "SHORT_FULL"}:
                            return captured  # Real body proof, not an event/selector timeout.
                    if (
                        _verification_document(html, page.url,
                            int(getattr(exc, "status_code", 0) or (response.status if response else 0)),
                            getattr(exc, "response_headers", {}), resolved, request, inspection=inspection)
                        and not request.recipe_parameters.get("_public_ephemeral")
                        and (not request.recipe_parameters.get("_maintenance_canary")
                             or request.recipe_parameters.get("_retain_recovery_probe"))
                    ):
                        page._doxagent_challenge_html = html
                        page._doxagent_challenge_status = int(getattr(exc, "status_code", 0) or (response.status if response else 0))
                        page._doxagent_challenge_headers = getattr(exc, "response_headers", {})
                        token = await self._retain_challenge(
                            lease, page, gate, identity, resolved, request
                        )
                        retained = True
                        return RuntimeResponse(
                            int(
                                getattr(exc, "status_code", 0)
                                or (response.status if response is not None else 0)
                            ),
                            page.url,
                            getattr(exc, "response_headers", {}),
                            body=html,
                            provenance=lease.provenance,
                            challenge_token=token,
                            recovery_id=getattr(page, "_doxagent_recovery_id", None),
                            assessment=getattr(page, "_doxagent_assessment", None),
                            challenge_target_id=getattr(
                                page, "_doxagent_original_target_id", gate.root_target_id
                            ),
                        )
                    logger.warning(
                        "browser document failure site=%s identity=%s html_bytes=%s "
                        "page_kind=%s access_reason=%s error=%s protocol_detail=%s",
                        resolved.site_id,
                        identity.identity_id,
                        len(html.encode("utf-8")),
                        getattr(inspection, "page_kind", "unknown"),
                        getattr(inspection, "access_reason", None),
                        type(exc).__name__,
                        (
                            re.sub(r"https?://[^\s'\"]+", "<url>", str(exc))[:240]
                            if str(exc).startswith("{'code':")
                            else "not_a_cdp_protocol_error"
                        ),
                    )
                    if isinstance(exc, _BrowserContentNotReady):
                        return RuntimeResponse(
                            response.status if response is not None else 0,
                            page.url,
                            {},
                            body=html
                            if len(html.encode("utf-8")) <= request.max_response_bytes
                            else "",
                            reason="browser_content_not_ready",
                            provenance=lease.provenance,
                        )
                raise
        finally:
            if hasattr(page, "remove_listener"):
                page.remove_listener("request", observe_request)
                page.remove_listener('requestfinished',observe_finished)
            if hasattr(page,"remove_listener"):
                page.remove_listener("response", observe_response)
            release_started = time.monotonic()
            if not retained and not keep_anchor and not getattr(page, "_doxagent_handoff_pending", False):
                await lease.__aexit__(None, None, None)
                if not hasattr(lease, "on_closed"):
                    await gate.close()
            command_timings["page_release_ms"] = int((time.monotonic()-release_started)*1000)
            command_timings["body_page_retained"] = int(bool(body_anchor and keep_anchor))

    async def _body_ready_document(self, page, response, observed, resolved, request, deadline):
        """Inspect only the new committed main document; no global lifecycle barrier."""
        from .verification import validate_capture
        previous = None
        probe_previous = None
        captured_at = float('-inf')
        html = ""
        while time.monotonic() < deadline:
            latest = observed()
            if latest is not None and latest.url == page.url:
                response = latest
            try:
                probe = None
                if hasattr(page,'evaluate'):
                    probe = await page.evaluate("""selector => {
                      let target; try { target=selector && document.querySelector(selector); } catch (_) {}
                      const root=target || document.querySelector('article') || document.body;
                      const text=root ? root.textContent || '' : '';
                      const ld=Array.from(document.querySelectorAll('script[type="application/ld+json"]')).map(s=>s.textContent || '').join('');
                      let hash=2166136261;
                      for (const value of [text,ld]) for (let i=0;i<value.length;i++) hash=Math.imul(hash ^ value.charCodeAt(i),16777619);
                      return [location.href,document.readyState,document.title,!!target,text.length,ld.length,hash];
                    }""", request.recipe_parameters.get('wait_selector'))
                if probe is not None and probe == probe_previous and time.monotonic()-captured_at < 1:
                    await asyncio.sleep(min(.25,max(0,deadline-time.monotonic())))
                    continue
                html = await page.content()
                probe_previous = probe
                captured_at = time.monotonic()
            except Exception as exc:
                # Verification can replace the committed document during a read.
                # Continue the same visit instead of reopening the whole route.
                message = str(exc).casefold()
                if not page.is_closed() and any(reason in message for reason in (
                    'page is navigating and changing the content',
                    'execution context was destroyed',
                    'cannot find context with specified id',
                )):
                    await asyncio.sleep(min(.1,max(0,deadline-time.monotonic())))
                    continue
                raise
            if len(html.encode('utf-8')) > getattr(request,'max_response_bytes',8_000_000):
                return html,response
            if html != previous:
                previous = html
                info = inspect_html(html, page.url, '', generic_extraction=False)
                if info.access_reason not in {None, 'render_required'}:
                    return html, response
                if response is not None and response.status == 202 and resolved.site_id == "newsfile":
                    # An AWS check document can look like an ordinary short
                    # page. Only its observed navigation to 200 can be ready.
                    await asyncio.sleep(min(.25, max(0, deadline-time.monotonic())))
                    continue
                if response is not None and 200 <= response.status < 300:
                    capture = RuntimeResponse(response.status, page.url, {}, body=html)
                    if validate_capture(capture, resolved).body in {'FULL','SHORT_FULL'}:
                        return html, response
                if resolved.site_id in {"prnewswire", "newsfile"}:
                    # A navigation-only shell is not release content. Keep
                    # observing this visit until the publisher body arrives.
                    await asyncio.sleep(min(.25, max(0, deadline-time.monotonic())))
                    continue
                if info.access_reason != 'render_required':
                    selector = request.recipe_parameters.get('wait_selector')
                    if not selector or await page.locator(selector).count():
                        return html, response
            await asyncio.sleep(min(.25, max(0,deadline-time.monotonic())))
        return html, response

    async def _wait_automatic_document(self, lease, page, gate, resolved, html, deadline):
        from .challenge_detection import assess

        # Leave time for frame assessment, durable ownership ACKs and the IPC
        # response. Consuming the whole parent budget discards a real new scene.
        end = min(deadline, time.monotonic() + resolved.challenge.automatic_wait_seconds)
        if lease.browser_cdp is not None and time.monotonic() < end:
            await self._focus_maintenance_target(lease.browser_cdp, gate.root_target_id)
        while time.monotonic() < end:
            assessment = assess(html, policy=resolved.challenge, blocked=True)
            if assessment.handling_mode == "HUMAN" or assessment.kind == "ACCESS_BLOCK":
                break
            await asyncio.sleep(min(2, max(0, end - time.monotonic())))
            session_id = None
            try:
                async with asyncio.timeout(min(3, max(.01, end - time.monotonic()))):
                    session_id = (await lease.browser_cdp.send("Target.attachToTarget", {
                        "targetId": gate.root_target_id, "flatten": True,
                    }))["sessionId"]
                    root = (await lease.browser_cdp.send("DOM.getDocument", {"depth": 0}, session_id=session_id))["root"]
                    html = (await lease.browser_cdp.send("DOM.getOuterHTML", {"nodeId": root["nodeId"]}, session_id=session_id))["outerHTML"]
            except Exception:
                break  # Unknown is retryable; a hung DOM is not proof of CAPTCHA failure.
            finally:
                if session_id:
                    try:
                        async with asyncio.timeout(1):
                            await lease.browser_cdp.send("Target.detachFromTarget", {"sessionId": session_id})
                    except Exception:
                        pass
            if inspect_html(html, page.url, "", generic_extraction=False).access_reason not in {"challenge_required","render_required"}:
                break
        return html

    async def _retain_challenge(
        self,
        lease: Any,
        page: Any,
        gate: Any,
        identity: BrowserIdentitySpec,
        resolved: ResolvedSite,
        request: AccessRequest,
    ) -> str | None:
        # One path for ordinary documents and recipes: preserve the actual tab,
        # remove navigation instrumentation, and let the service pause its identity.
        from datetime import timedelta

        from .challenge_detection import allowed_frame_url, assess, observe_frames
        from .governance_models import BrowserRecovery
        from .recovery import recovery_context
        from .schema import utc_now

        page._doxagent_handoff_pending = True
        assessment = assess(
            getattr(page, "_doxagent_challenge_html", ""),
            status=getattr(page, "_doxagent_challenge_status", 0),
            headers=getattr(page, "_doxagent_challenge_headers", {}),
            policy=resolved.challenge, blocked=True, frame_html=await observe_frames(page),
            frame_urls=[f.url for f in getattr(page, 'frames', []) if allowed_frame_url(f.url)],
        )
        page._doxagent_assessment = assessment.model_dump(mode="json")

        async def transfer():
            allocation_id = getattr(page, "_doxagent_allocation_id", None)
            if allocation_id is None:
                target = await self.target_owner.event(
                    "allocate",
                    {
                        "identity_id": identity.identity_id,
                        "instance_id": lease.provenance.instance_id,
                        "epoch": lease.provenance.generation,
                    },
                )
                allocation_id = target["allocation_id"]
                await self.target_owner.event(
                    "bind",
                    {
                        "allocation_id": allocation_id,
                        "target_id": gate.root_target_id,
                    },
                )
            recovery = BrowserRecovery.model_validate(
                await self.target_owner.event(
                    "recovery",
                    BrowserRecovery(
                        scope_id=str(
                            resolved.match_evidence.get("scope_id")
                            or f"publisher:{resolved.site_id}"
                        ),
                        identity_id=identity.identity_id,
                        site_id=resolved.site_id,
                        original_target_id=gate.root_target_id,
                        original_instance_id=lease.provenance.instance_id,
                        original_url=page.url,
                        original_allocation_id=allocation_id,
                        assessment=assessment.model_dump(mode="json"),
                        handling_mode=assessment.handling_mode,
                        affected_contexts=[recovery_context(request)],
                        next_probe_at=utc_now() + timedelta(seconds=(
                            300 if assessment.handling_mode == "HUMAN"
                            else resolved.challenge.automatic_wait_seconds + 60
                        )),
                    ).model_dump(mode="json"),
                )
            )
            page._doxagent_recovery_id = recovery.recovery_id
            page._doxagent_challenge_task_id = recovery.challenge_task_id
            page._doxagent_owner_ref = recovery.challenge_task_id or recovery.recovery_id
            token = recovery.challenge_task_id or recovery.recovery_id
            page._doxagent_original_target_id = recovery.original_target_id
            await gate.close()
            if recovery.original_allocation_id != allocation_id:
                await lease.__aexit__(None, None, None)
                return recovery.challenge_task_id if recovery.handling_mode == 'HUMAN' else None
            self._maintenance_pages[token] = _MaintenancePage(
                lease,
                page,
                gate,
                identity.profile_id,
                identity.identity_id,
                resolved.site_id,
                request.url,
                navigation_state="READY",
            )
            await lease.abandon()
            # The original is now durably human-owned and business capacity is
            # released. A failed screenshot must not prevent fallback/handoff.
            if hasattr(self, "evidence_store"):
                task = asyncio.create_task(self._capture_challenge_evidence(
                    lease, page, gate, identity, resolved, request,
                    getattr(page, "_doxagent_challenge_html", ""), phase="confirmed",
                ), name="challenge-evidence")
                self._ownership_transfers.add(task)
                task.add_done_callback(self._ownership_transfers.discard)
            return recovery.challenge_task_id if recovery.handling_mode == 'HUMAN' else None

        transfer_task = asyncio.create_task(transfer(), name="challenge-ownership-transfer")
        if not hasattr(self, "_ownership_transfers"):
            self._ownership_transfers = set()
        self._ownership_transfers.add(transfer_task)
        transfer_task.add_done_callback(self._ownership_transfers.discard)
        return await asyncio.shield(transfer_task)

    async def _capture_challenge_evidence(
        self, lease, page, gate, identity, resolved, request, html, *, phase, url=None
    ):
        from .challenge_evidence import cdp_screenshot

        store = getattr(self, "evidence_store", None)
        target_id = gate.root_target_id
        if store is None or not target_id:
            return None
        if not html:
            # Used after handoff; do not wait for main-thread JS to respond.
            html = getattr(page, "_doxagent_challenge_html", "")
        context = {
            "scope_id": str(
                resolved.match_evidence.get("scope_id") or f"publisher:{resolved.site_id}"
            ),
            "site_id": resolved.site_id, "identity_id": identity.identity_id,
            "browser_instance_id": lease.provenance.instance_id, "target_id": target_id,
            "operation_id": request.operation_id, "url": url or request.url,
        }
        evidence_id = await store.capture(
            context, html, phase=phase,
            screenshot=lambda: cdp_screenshot(lease.browser_cdp, target_id),
            status=getattr(page, "_doxagent_challenge_status", 0),
            headers=getattr(page, "_doxagent_challenge_headers", {}),
            policy=resolved.challenge,
            assessment=getattr(page, "_doxagent_assessment", None) if phase == "confirmed" else None,
        )
        if phase == "first" and evidence_id:
            page._doxagent_evidence_first = True
        return evidence_id

    async def auto_login_reuters(self, identity, egress, credentials, request):
        """Optional regular login, using the same identity and no Viewer claim."""
        from .recovery import reuters_login_form

        resolved = (await registry_io(self.resolver.resolve, request.url))
        if resolved.site_id != "reuters":
            raise ValueError("auto_login_site_not_supported")
        if request.origin_scope_id:
            resolved = resolved.model_copy(update={"match_evidence": {
                **resolved.match_evidence, "scope_id": request.origin_scope_id}})
        deadline = time.monotonic() + 35
        lease = await self.browser_runtimes.page(identity, egress, deadline=deadline)
        gate = None
        retained = False
        try:
            async with asyncio.timeout_at(deadline):
                page = await lease.__aenter__()
                gate = _DocumentNavigationGate(page, self.resolver, resolved, lease.browser_cdp)
                await gate.start()
                await page.goto(request.url, wait_until="domcontentloaded", timeout=15000)
                result = await reuters_login_form(page, credentials)
                if result["status"] == "CHALLENGE_REQUIRED":
                    page._doxagent_challenge_html = await page.content()
                    await self._retain_challenge(lease, page, gate, identity, resolved, request)
                    retained = True
                return result
        except Exception:
            return {"status": "LOGIN_ATTEMPT_FAILED"}  # Do not expose Playwright form errors.
        finally:
            credentials.clear()
            if gate and not retained:
                await gate.close()
            if not retained:
                await lease.__aexit__(None, None, None)

    async def probe_recovery(self, request, identity, egress):
        request = request.model_copy(update={"recipe_parameters": {
            **request.recipe_parameters, "_maintenance_canary": True, "_recovery_probe": True,
        }})
        resolved = (await registry_io(self.resolver.resolve, request.url))
        if request.origin_scope_id:
            resolved = resolved.model_copy(update={"match_evidence": {
                **resolved.match_evidence, "scope_id": request.origin_scope_id}})
        from contextlib import AsyncExitStack
        deadline = time.monotonic() + request.remaining_budget_ms / 1000
        async with AsyncExitStack() as stack:
            if getattr(self, "navigation_pacer", None):
                await stack.enter_async_context(self.navigation_pacer.control_navigation(
                    identity.identity_id, interval_ms=identity.access.min_interval_ms, deadline=deadline))
            return await self._browser(request.model_copy(update={
                "remaining_budget_ms": max(1, int((deadline - time.monotonic()) * 1000)),
            }), resolved, identity, egress)

    async def observe_recovery(self, recovery, identity):
        from .governance_repository import GovernanceRepository
        from .recovery import retained_token
        _, maintained = retained_entry(self._maintenance_pages, identity.identity_id, recovery.original_instance_id,
            recovery.original_target_id, (await registry_io(retained_token, GovernanceRepository(self.repository), recovery)))
        if not maintained or maintained.page.is_closed():
            raise RuntimeError("original_challenge_target_lost")
        if maintained.identity_id != identity.identity_id:
            raise RuntimeError("exact_recovery_target_ownership_required")
        return RuntimeResponse(0, maintained.page.url, {}, body=await maintained.page.content(),
                               provenance=maintained.lease.provenance)

    async def close_recovery(self, recovery, identity):
        from .governance_repository import GovernanceRepository
        from .recovery import retained_token
        store = GovernanceRepository(self.repository)
        token, maintained = retained_entry(self._maintenance_pages, identity.identity_id, recovery.original_instance_id,
            recovery.original_target_id, (await registry_io(retained_token, store, recovery)))
        target = (await registry_io(store.get_target, recovery.original_allocation_id or ''))
        if maintained and target:
            maintained.page._doxagent_owner_ref = target.owner_ref
        await self.close_login(token)

    async def reset_egress(self, egress_id: str) -> None:
        stale = [key for key in self._http_sessions if key[1] == egress_id]
        for key in stale:
            session = self._http_sessions.pop(key)
            closed = session.close()
            if inspect.isawaitable(closed):
                await closed
        async with self.browser_pool._lock:
            profile_ids = [
                key
                for key, entry in self.browser_pool._entries.items()
                if entry.egress.egress_id == egress_id and entry.active_pages == 0
            ]
        for profile_id in profile_ids:
            await self.browser_pool.close_profile_if_idle(profile_id, reason="egress_reset")

    async def open_login(
        self,
        profile: BrowserProfile,
        egress: ProxyEgress,
        url: str,
        *,
        token: str | None = None,
        identity: BrowserIdentitySpec | None = None,
        site_id: str | None = None,
    ) -> dict[str, str]:
        await public_url(url, trusted_proxy_dns=True)
        host = urlsplit(url).hostname or ""
        target_site_id = site_id or profile.site_id
        initial = (await registry_io(self.resolver.resolve, url))
        if initial.site_id != target_site_id and not (await registry_io(self.resolver.supports_host,
            target_site_id, host
        )):
            raise ValueError("maintenance URL does not belong to the profile site")
        site_spec = (await registry_io(self.repository.get_strategy, target_site_id))
        if site_spec is None:
            raise ValueError("profile site strategy is unavailable")
        resolved = (await registry_io(self.resolver.resolve,
            next((f"https://{rule.host}/" for rule in site_spec.domains if not rule.exclude), url)
        ))
        effective_identity = identity or BrowserIdentitySpec(
            identity_id=profile.profile_id,
            revision=1,
            runtime_kind=BrowserRuntimeKind.MANAGED_PLAYWRIGHT,
            profile_id=profile.profile_id,
            egress_id=egress.egress_id,
            environment=profile.environment,
        )
        lease = None
        gate = None
        stage = "page_allocation"
        try:
            deadline = time.monotonic() + 30
            async with asyncio.timeout_at(deadline):
                lease = await self.browser_runtimes.page(
                    effective_identity, egress, deadline=deadline
                )
                page = await lease.__aenter__()
                if target_site_id == "reuters":
                    from .reuters_storage import prepare_reuters_storage
                    await prepare_reuters_storage(page, force=True)
                stage = "navigation_gate"
                gate = _DocumentNavigationGate(page, self.resolver, resolved, lease.browser_cdp)
                await gate.start()
        except BaseException as exc:
            try:
                if gate is not None:
                    await gate.close()
            finally:
                if lease is not None:
                    await lease.__aexit__(None, None, None)
            if not isinstance(exc, Exception):
                raise
            raise MaintenanceOpenError(stage) from exc
        session_token = token or uuid4().hex
        allocation_id = getattr(page, "_doxagent_allocation_id", None)
        if allocation_id:
            owned = await self.target_owner.event(
                "login",
                {
                    "allocation_id": allocation_id,
                    "session_id": session_token,
                    "site_id": target_site_id,
                },
            )
            page._doxagent_owner_ref = owned["owner_ref"]
        await lease.abandon()
        maintained = _MaintenancePage(
            lease,
            page,
            gate,
            profile.profile_id,
            effective_identity.identity_id,
            target_site_id,
        )
        self._maintenance_pages[session_token] = maintained
        viewer_ready = True
        try:
            async with asyncio.timeout(5):
                await self.browser_runtimes.select_maintenance(effective_identity)
        except Exception as exc:
            viewer_ready = False  # The durable LOGIN page is not a disposable viewer connection.
            logging.getLogger(__name__).warning(
                "maintenance_viewer_select_failed error_type=%s", type(exc).__name__
            )
        if viewer_ready:
            await self._focus_maintenance_target(lease.browser_cdp, gate.root_target_id)
        maintained.navigation_task = asyncio.create_task(
            self._navigate_maintenance(maintained, url), name="site-login-navigation"
        )
        return {
            "login_token": session_token,
            "url": page.url,
            "identity_id": effective_identity.identity_id,
            "runtime_kind": effective_identity.runtime_kind.value,
            "navigation_state": maintained.navigation_state,
            "target_id": gate.root_target_id or "",
            "allocation_id": allocation_id or "",
            "browser_instance_id": lease.provenance.instance_id,
            "viewer_ready": viewer_ready,
        }

    async def _navigate_maintenance(self, maintained: _MaintenancePage, url: str) -> None:
        """Navigate on the existing owner socket; retain the window on transport failure."""
        cdp = maintained.lease.browser_cdp
        session_id = None
        try:
            async with asyncio.timeout(30):
                attachment = await cdp.send(
                    "Target.attachToTarget",
                    {"targetId": maintained.gate.root_target_id, "flatten": True},
                )
                session_id = str(attachment["sessionId"])
                result = await cdp.send("Page.navigate", {"url": url}, session_id=session_id)
                if result.get("errorText"):
                    raise RuntimeError(str(result["errorText"]))
                maintained.navigation_state = "READY"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            maintained.navigation_state = "FAILED"
            match = re.search(r"(?:net::)?ERR_[A-Z_]+", str(exc))
            maintained.navigation_error = match.group(0) if match else type(exc).__name__
        finally:
            if session_id:
                try:
                    async with asyncio.timeout(2):
                        await cdp.send("Target.detachFromTarget", {"sessionId": session_id})
                except Exception:
                    pass

    @staticmethod
    async def _finish_maintenance_navigation(maintained: _MaintenancePage) -> None:
        task = maintained.navigation_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            maintained.navigation_task = None

    async def inspect_login(self, token: str) -> dict[str, str]:
        maintained = self._maintenance_pages.get(token)
        if maintained is None:
            raise KeyError(token)
        return {
            "url": maintained.page.url,
            "title": "",
            "navigation_state": maintained.navigation_state,
            "navigation_error": maintained.navigation_error,
        }

    async def adopt_challenge(
        self,
        profile: BrowserProfile,
        egress: ProxyEgress,
        *,
        identity: BrowserIdentitySpec,
        site_id: str,
        token: str,
    ) -> dict[str, str]:
        maintained = self._maintenance_pages.get(token)
        if maintained is None:
            return await self.recover_login(
                profile, egress, identity=identity, site_id=site_id, token=token
            )
        if (
            maintained.profile_id != profile.profile_id
            or maintained.identity_id != identity.identity_id
            or maintained.site_id != site_id
        ):
            raise ValueError("challenge session binding mismatch")
        if profile.challenge_url:
            maintained.challenge_url = profile.challenge_url
            await maintained.gate.close()
            records = await self.target_owner.event("list", {
                "identity_id": identity.identity_id, "instance_id": maintained.lease.provenance.instance_id})
            owned = next((r for r in records if r["target_id"] == maintained.gate.root_target_id), None)
            if owned:
                maintained.page._doxagent_owner_ref = owned["owner_ref"]
        await self.browser_runtimes.select_maintenance(identity)
        await self._focus_maintenance_target(
            maintained.lease.browser_cdp, maintained.gate.root_target_id
        )
        return {
            "login_token": token,
            "url": maintained.page.url,
            "identity_id": identity.identity_id,
            "runtime_kind": identity.runtime_kind.value,
            "challenge_url": maintained.challenge_url or "",
            "navigation_state": maintained.navigation_state,
        }

    async def recover_login(
        self,
        profile: BrowserProfile,
        egress: ProxyEgress,
        *,
        identity: BrowserIdentitySpec,
        site_id: str,
        token: str,
    ) -> dict[str, str]:
        previous = self._maintenance_pages.pop(token, None)
        if previous is not None:
            await self._finish_maintenance_navigation(previous)
            # A driver death invalidates Python handles, not the native login
            # window. Release the old controller permits without closing it.
            try:
                async with asyncio.timeout(3):
                    await previous.gate.close()
            except Exception:
                pass
            await previous.lease.abandon()
        site_spec = (await registry_io(self.repository.get_strategy, site_id))
        if site_spec is None:
            raise ValueError("site strategy is unavailable")
        resolved = (await registry_io(self.resolver.resolve,
            next(
                (f"https://{rule.host}/" for rule in site_spec.domains if not rule.exclude),
                site_spec.auth.login_url or "",
            )
        ))
        lease = await self.browser_runtimes.recover_page(
            identity, egress, target_id=profile.challenge_target_id
        )
        page = await lease.__aenter__()
        gate = _DocumentNavigationGate(page, self.resolver, resolved, lease.browser_cdp)
        try:
            target_id = profile.challenge_target_id
            records = await self.target_owner.event(
                "list",
                {
                    "identity_id": identity.identity_id,
                    "instance_id": lease.provenance.instance_id,
                },
            )
            owned = next(
                (
                    r
                    for r in records
                    if r["target_id"] == target_id and r["owner_kind"] in {"CHALLENGE", "LOGIN"}
                ),
                None,
            )
            if not owned:
                raise RuntimeError("exact_maintenance_target_ownership_required")
            page._doxagent_target_id = target_id
            page._doxagent_allocation_id = owned["allocation_id"]
            page._doxagent_target_owner = self.target_owner
            page._doxagent_owner_ref = owned["owner_ref"]
            gate.root_target_id = target_id
            if profile.challenge_url is None:
                await gate.start()
            await self.browser_runtimes.select_maintenance(identity)
            await self._focus_maintenance_target(lease.browser_cdp, target_id)
        except Exception:
            external_lease: Any = lease
            await external_lease.abandon()
            raise
        self._maintenance_pages[token] = _MaintenancePage(
            lease,
            page,
            gate,
            profile.profile_id,
            identity.identity_id,
            site_id,
            challenge_url=profile.challenge_url,
            navigation_state="READY",
        )
        await lease.abandon()
        return {
            "login_token": token,
            "url": page.url,
            "identity_id": identity.identity_id,
            "runtime_kind": identity.runtime_kind.value,
            "target_id": target_id,
            "allocation_id": owned["allocation_id"],
            "browser_instance_id": lease.provenance.instance_id,
        }

    @staticmethod
    async def _focus_maintenance_target(cdp, target_id):
        # Selecting a verified RFB endpoint and focusing a tab are independent.
        # A slow/rejected window-manager focus must not suppress a working Viewer.
        try:
            async with asyncio.timeout(1):
                await cdp.send("Target.activateTarget", {"targetId": target_id})
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "maintenance_target_focus_pending error_type=%s", type(exc).__name__
            )

    async def verify_login(
        self, token: str, article_url: str, *, timeout_ms: int = 30_000
    ) -> RuntimeResponse:
        maintained = self._maintenance_pages.get(token)
        if maintained is None:
            raise KeyError(token)
        await public_url(article_url, trusted_proxy_dns=True)
        identity = (await registry_io(self.repository.get_identity, maintained.identity_id))
        if identity is None:
            raise KeyError(maintained.identity_id)
        resolved = (await registry_io(self.resolver.resolve, article_url))
        if resolved.site_id != maintained.site_id:
            raise ValueError("verification URL belongs to another publisher")
        original_html = await self._maintenance_document(maintained)
        original = inspect_html(
            original_html, maintained.page.url, "", generic_extraction=resolved.site_id != "barrons"
        )
        if original.access_reason == "challenge_required":
            return RuntimeResponse(
                0,
                maintained.page.url,
                {},
                reason="challenge_required",
                body=original_html,
                challenge_cleared=False,
            )
        # The original human tab is never navigated by verification. A separate,
        # owned temporary target exercises the same body operation as production.
        request = AccessRequest(
            operation_id=f"maintenance-verify:{uuid4().hex}",
            purpose="BODY",
            url=article_url,
            mode=AccessMode.BROWSER,
            remaining_budget_ms=timeout_ms,
            recipe_parameters={"_maintenance_canary": True},
        )
        response = await self._browser(
            request,
            resolved,
            identity,
            (await registry_io(self.repository.get_egress, identity.egress_id)),
        )
        recognized = original.page_kind in {"article", "listing", "quote"} or (
            original.access_reason in {"subscription_required", "login_required"}
        )
        inspection = inspect_html(
            response.body, response.final_url, "", generic_extraction=resolved.site_id != "barrons"
        )
        response.challenge_cleared = recognized or (
            response.status_code in range(200, 300)
            and inspection.page_kind == "article"
            and inspection.access_reason != "challenge_required"
        )
        return response

    async def _maintenance_document(self, maintained):
        deadline = time.monotonic() + 3
        while True:
            try:
                if (urlsplit(maintained.page.url).hostname in {"bloomberg.com", "www.bloomberg.com"}
                        and urlsplit(maintained.page.url).path.startswith(("/news/articles/", "/news/features/", "/opinion/articles/"))):
                    from .bloomberg_document import capture_document

                    return (await capture_document(maintained.page, timeout=2.5))[0]
                return await maintained.page.content()
            except Exception as exc:
                message = str(exc).lower()
                if not any(
                    marker in message
                    for marker in (
                        "page is navigating",
                        "execution context was destroyed",
                        "most likely because of a navigation",
                        "no frame with given id",
                    )
                ):
                    raise
                if time.monotonic() >= deadline:
                    raise RuntimeError("maintenance_document_still_navigating") from None
                await asyncio.sleep(0.1)

    async def inspect_challenge(self, token: str) -> RuntimeResponse:
        maintained = self._maintenance_pages.get(token)
        if maintained is None:
            raise KeyError(token)
        started = time.monotonic()
        logger.warning("maintenance_inspection identity=%s phase=read", maintained.identity_id)
        html = await self._maintenance_document(maintained)
        logger.warning(
            "maintenance_inspection identity=%s phase=classify elapsed=%.3f bytes=%s",
            maintained.identity_id, time.monotonic() - started, len(html),
        )
        info = inspect_html(html, maintained.page.url, "", generic_extraction=False)
        if info.access_reason == "challenge_required" and hasattr(self, "evidence_store"):
            identity = (await registry_io(self.repository.get_identity, maintained.identity_id))
            url = maintained.challenge_url or maintained.page.url
            resolved = (await registry_io(self.resolver.resolve(url).model_copy, update={"site_id": maintained.site_id}))
            await self._capture_challenge_evidence(
                maintained.lease, maintained.page, maintained.gate, identity, resolved,
                AccessRequest(operation_id=f"maintenance-inspect:{token}", purpose="LOGIN",
                              mode=AccessMode.BROWSER, url=url),
                html, phase="confirmed", url=maintained.page.url,
            )
        logger.warning(
            "maintenance_inspection identity=%s phase=classified elapsed=%.3f kind=%s",
            maintained.identity_id, time.monotonic() - started, info.page_kind,
        )
        recognized = info.page_kind in {"article", "listing", "quote"} or info.access_reason in {
            "subscription_required",
            "login_required",
        }
        return RuntimeResponse(
            0,
            maintained.page.url,
            {},
            body=html,
            challenge_cleared=recognized,
            reason=info.access_reason or "original_page_inspected",
            provenance=maintained.lease.provenance,
            challenge_target_id=maintained.gate.root_target_id,
        )

    async def verify_crawler(self, token: str, request: AccessRequest) -> RuntimeResponse:
        maintained = self._maintenance_pages.get(token)
        if maintained is None:
            raise KeyError(token)
        identity = (await registry_io(self.repository.get_identity, maintained.identity_id))
        resolved = (await registry_io(self.resolver.resolve, request.url))
        if resolved.site_id != maintained.site_id:
            raise ValueError("crawler canary belongs to another site")
        request = request.model_copy(
            update={
                "recipe_parameters": {
                    **request.recipe_parameters,
                    "_maintenance_canary": True,
                }
            }
        )
        return await self._browser(
            request, resolved, identity, (await registry_io(self.repository.get_egress, identity.egress_id))
        )

    async def close_login(self, token: str) -> str:
        maintained = self._maintenance_pages.get(token)
        if maintained is None:
            raise KeyError(token)
        profile_id = maintained.profile_id
        await self._finish_maintenance_navigation(maintained)
        try:
            await maintained.gate.close()
        finally:
            # A human page has already relinquished its business lease. Closing
            # it is an explicit ownership operation, not another permit release.
            await _close_owned_page(maintained.page, maintained.lease.browser_cdp,
                                    owner_ref=getattr(maintained.page, "_doxagent_owner_ref", None)
                                    or getattr(maintained.page, "_doxagent_challenge_task_id", None) or token)
            await maintained.lease.__aexit__(None, None, None)
        self._maintenance_pages.pop(token, None)
        return profile_id


async def _capture_barrons_ticker_cards(page: Any) -> str:
    """Compatibility entrypoint for bounded native-browser stock-news capture."""
    from doxagent.message_bus_v2.barrons_sources import capture_barrons_ticker_news

    return await capture_barrons_ticker_news(page, page.url)


async def _expand_article(page: Any) -> None:
    for selector in (
        "button:has-text('Continue Reading')",
        "button:has-text('Read more')",
        "button:has-text('Show more')",
    ):
        try:
            locator = page.locator(selector).first
            if await locator.is_visible(timeout=250):
                await locator.click(timeout=1_000)
                await asyncio.sleep(0.25)
                return
        except Exception:
            continue


def _retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        result = float(value)
        return max(0.0, min(result, 3_600.0)) if result < float("inf") else None
    except ValueError:
        return None


def _filtered_headers(headers: dict[str, str]) -> dict[str, str]:
    forbidden = {"set-cookie", "cookie", "authorization", "proxy-authorization"}
    return {key: value for key, value in headers.items() if key.casefold() not in forbidden}


__all__ = ["OwnerFileLock", "PersistentBrowserPool", "RuntimeResponse", "SiteAccessRuntime"]
