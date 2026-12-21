"""Two shared press-release streams, using existing captures and distribution."""

import asyncio
import json
import re
from collections import OrderedDict
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import websockets

from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    SourceDefinition,
    SourceKind,
    canonical_json,
    new_id,
    sha256_text,
    utc_now,
)

IBKR = "ibkr_broadtape_press"
SYNOPTIC = "synoptic_prnewswire"
IDS = {IBKR, SYNOPTIC}
STREAM_ID = "01M59VCCSSSPX869ABKCDDNW1Z"
WS = "wss://ws-preview.api.synoptic.com/v1/on-stream-post?streamIds=" + STREAM_ID
REST = "https://api.synoptic.com/v1/streams/" + STREAM_ID + "/preview?limit=30"


def initial_sources():
    return [
        SourceDefinition(
            source_id=sid,
            display_name=name,
            kind=SourceKind.API,
            acquisition_mode=AcquisitionMode.MASSIVE_DISTRIBUTION,
            content_language="en",
            adapter_ref="builtin:press_stream@1",
            entry_url=url,
            scheduler_group=sid,
            distribution_policy=DistributionPolicy(jev_enabled=False, require_complete_body=True),
        )
        for sid, name, url in [
            (IBKR, "IBKR / BroadTape Press Releases", "ibkr://DJ:N_PRL"),
            (SYNOPTIC, "Synoptic / PR Newswire", REST),
        ]
    ]


def synoptic_message(post):
    from .schema import RawMessageInput
    from .technology_sources import plain

    if post.get("streamId") != STREAM_ID:
        return None
    fields = post.get("vendorMetadata") or {}
    meta = post.get("metadata") or {}
    url = fields.get("url") or meta.get("sourceLink")
    p = urlsplit(url or "")
    if (
        p.scheme != "https"
        or p.hostname not in {"www.prnewswire.com", "prnewswire.com"}
        or not p.path.startswith("/news-releases/")
    ):
        return None
    title = fields.get("headline") or meta.get("headline")
    if not title or not post.get("id"):
        return None
    raw = fields.get("body") or ""
    body = plain(raw) if raw else None
    complete = bool(
        body
        and 120 <= len(body) < 3900
        and len(raw) < 3900
        and not body.endswith(("...", "…"))
        and not fields.get("bodyTruncated")
        and re.search(r"\bSOURCE\b|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", body[-600:])
    )
    # createdAt is Synoptic's ingestion clock, never a claimed publisher clock.
    published = meta.get("sourceTimestamp")
    stamp = datetime.fromisoformat((published or post["createdAt"]).replace("Z", "+00:00"))
    return RawMessageInput(
        external_id=post["id"],
        source_item_key=post["id"],
        title=title,
        summary=fields.get("companyName"),
        body=body,
        url=url,
        source="PR Newswire",
        publisher_name="PR Newswire",
        published_at=stamp,
        publication_time_basis="EXACT" if published else "UNKNOWN_FIRST_SEEN",
        raw_payload={
            "post_id": post["id"],
            "stream_id": STREAM_ID,
            "synoptic_body": body,
            "synoptic_complete": complete,
        },
        metadata={
            "provider": "synoptic",
            "language": "en",
            "company_name": fields.get("companyName"),
            "synoptic_created_at": post["createdAt"],
            "preview_delay_seconds": 10,
            "identity_evidence": {"id_kind": "provider_article", "url_kind": "article"},
        },
    )


class PressStream:
    def __init__(self, owner, sid):
        self.owner, self.sid = owner, sid
        self.session = new_id("press-stream")
        self.seen = OrderedDict()
        self.health = {}
        self.received = 0

    def roster(self):
        c = self.owner.config
        s = c.sources.get(self.sid)
        bs = (
            [
                b
                for b in c.bindings.values()
                if b.source_id == self.sid and c.allowed(b, utc_now(), control=self.owner._control)
            ]
            if s and s.enabled
            else []
        )
        return s, sorted(bs, key=lambda b: b.binding_id)

    async def status(self, state, **details):
        self.health.update(
            state=state,
            at=utc_now().isoformat(),
            session=self.session,
            received=self.received,
            **details,
        )
        self.health["bindings"] = [
            b.binding_id for b in self.owner.config.bindings.values() if b.source_id == self.sid
        ]
        self.health["active_bindings"] = [b.binding_id for b in self.roster()[1]]
        await self.owner.persist(self.owner.store.meta, self.sid + ":stream", dict(self.health))

    async def capture(self, message):
        s, bs = self.roster()
        if message is None or not bs:
            return
        signature = sha256_text(
            canonical_json(
                [
                    self.sid,
                    message.external_id,
                    message.url,
                    message.title,
                    message.body,
                    message.summary,
                    [
                        (
                            b.binding_id,
                            b.version,
                            self.owner.config.terms[b.ticker][0]
                            if b.ticker in self.owner.config.terms
                            else 0,
                        )
                        for b in bs
                    ],
                ]
            )
        )
        if signature in self.seen:
            return
        observed = message.metadata.get("acquisition_received_at") or utc_now().isoformat()
        terms = self.owner.config.terms
        payload = {
            "source_id": self.sid,
            "delivery_mode": s.delivery_mode,
            "bootstrap": False,
            "targets": [
                {
                    "binding_id": b.binding_id,
                    "ticker": b.ticker,
                    "terms_revision": terms[b.ticker][0] if b.ticker in terms else 0,
                }
                for b in bs
            ],
            "result": {"messages": [message.model_dump(mode="json")]},
            "admission": {"observed_at": observed},
            "input_keys": [signature],
        }
        await self.owner.persist(
            self.owner.store.capture_stream, s, bs, payload, observed, self.session,
            _lane_priority=0,
        )
        self.received += 1
        self.health["last_capture_at"] = observed
        self.seen[signature] = True
        while len(self.seen) > 4096:
            self.seen.popitem(last=False)


class SynopticStream(PressStream):
    def __init__(self, owner):
        super().__init__(owner, SYNOPTIC)

    async def recover(self, client):
        response = await client.get(REST)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data.get("items"), list):
            raise ValueError("synoptic_preview_contract_changed")
        for post in reversed(data["items"]):
            await self.capture(synoptic_message(post))
        await self.status(
            "CONNECTED",
            preview_count=len(data["items"]),
            recovery_scope="LATEST_30_ONLY",
            history_coverage="UNPROVEN",
        )

    async def consume(self, stop):
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            # Connect first, so posts arriving during REST recovery stay queued.
            async with websockets.connect(
                WS, open_timeout=15, max_queue=32, max_size=256 * 1024, proxy=None
            ) as ws:
                # A REST outage must not stop a working live connection.
                try:
                    await self.recover(client)
                except Exception as exc:
                    await self.status("CONNECTED_RECOVERY_FAILED", error=type(exc).__name__)

                async def delayed_recovery():
                    # Guest preview is ten seconds delayed. A second overlapping
                    # snapshot covers posts not yet REST-visible on reconnect.
                    await asyncio.sleep(12)
                    try:
                        await self.recover(client)
                    except Exception as exc:
                        await self.status("CONNECTED_RECOVERY_FAILED", error=type(exc).__name__)

                recovery = asyncio.create_task(delayed_recovery())
                began = asyncio.get_running_loop().time()
                try:
                    await self.read_socket(ws, stop, began)
                finally:
                    recovery.cancel()
                    await asyncio.gather(recovery, return_exceptions=True)

    async def read_socket(self, ws, stop, began):
        while not stop.is_set() and self.roster()[1]:
            # Reconnect before the documented 15-minute guest lifetime.
            if asyncio.get_running_loop().time() - began >= 870:
                return
            try:
                raw = await asyncio.wait_for(ws.recv(), 1)
            except TimeoutError:
                continue
            event = json.loads(raw)
            if event.get("event") in {"error", "subscription.error"}:
                raise RuntimeError("synoptic_subscription_rejected")
            if event.get("event") == "sub_ack":
                await self.status("CONNECTED", subscription_ack_at=utc_now().isoformat())
            if event.get("event") == "keep-alive":
                if (
                    not hasattr(self, "_heartbeat")
                    or asyncio.get_running_loop().time() - self._heartbeat > 30
                ):
                    await self.status("CONNECTED", provider_keepalive_at=utc_now().isoformat())
                    self._heartbeat = asyncio.get_running_loop().time()
            if event.get("event") == "stream.post.created":
                await self.capture(synoptic_message(event["data"]))
                await self.status(
                    "CONNECTED",
                    last_event_at=utc_now().isoformat(),
                    recovery_scope="LATEST_30_ONLY",
                )

    async def run(self, stop):
        failures = 0
        while not stop.is_set():
            if not self.roster()[1]:
                if self.health.get("state") != "IDLE":
                    await self.status("IDLE")
                await asyncio.sleep(1)
                continue
            try:
                await self.consume(stop)
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                failures += 1
                delay = min(60, 2 ** min(failures, 6))
                await self.status("RETRY_WAIT", error=type(exc).__name__, retry_seconds=delay)
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except TimeoutError:
                    pass


class BroadTapeStream(PressStream):
    def __init__(self, owner):
        super().__init__(owner, IBKR)

    async def run(self, stop):
        adapter = self.owner.adapters._builtins["ibkr_news"]
        gateway = adapter.gateway
        slots = asyncio.Semaphore(2)  # Reserve shared SDK capacity for ticker news.
        active = {}
        self._retry_at = {}

        async def deliver(row):
            async with slots:
                async for batch in adapter._complete_rows([row], gateway._app):
                    result = adapter._result(
                        SimpleNamespace(requested_at=utc_now(), checkpoint={}),
                        batch,
                        {"provider_names": dict(gateway._app.providers)},
                    )
                    for m in result.messages:
                        await self.capture(m)
                    if any(
                        item.get("articleType") != 0 or not item.get("articleText")
                        for item in batch
                    ):
                        raise RuntimeError("broadtape_sdk_body_pending")
                with gateway._stream_lock:
                    gateway._stream["__broadtape__"].remove(row)
                self._retry_at.pop((row["providerCode"], row["articleId"], row["time"]), None)

        try:
            while not stop.is_set():
                try:
                    if not self.roster()[1]:
                        if self.health.get("state") != "IDLE":
                            await self.status("IDLE")
                        with gateway._lock:
                            rid = gateway._subscriptions.pop("__broadtape__", None)
                            if rid and gateway._app and gateway._app.isConnected():
                                gateway._app.cancelMktData(rid)
                        await asyncio.sleep(1)
                        continue
                    if (
                        not gateway._app
                        or not gateway._app.isConnected()
                        or "__broadtape__" not in gateway._subscriptions
                    ):
                        await adapter._sdk(gateway.connect)
                        await adapter._sdk(gateway._subscribe, gateway._app, "__broadtape__")
                    rid = gateway._subscriptions["__broadtape__"]
                    rejected = [e for e in gateway._app.errors if e.startswith(str(rid) + ":")]
                    if rejected:
                        gateway._subscriptions.pop("__broadtape__", None)
                        gateway._app.cancelMktData(rid)
                        raise RuntimeError("broadtape_subscription_rejected:" + rejected[-1])
                    for key, task in tuple(active.items()):
                        if task.done():
                            active.pop(key)
                            try:
                                task.result()
                            except Exception as exc:
                                await self.status("BODY_RETRY", error=type(exc).__name__)
                                self._retry_at[key] = asyncio.get_running_loop().time() + 10
                    with gateway._stream_lock:
                        rows = list(gateway._stream["__broadtape__"])
                    for row in rows:
                        key = (row["providerCode"], row["articleId"], row["time"])
                        if (
                            key not in active
                            and len(active) < 12
                            and self._retry_at.get(key, 0) <= asyncio.get_running_loop().time()
                        ):
                            active[key] = asyncio.create_task(deliver(row))
                    if (
                        not hasattr(self, "_last_status")
                        or asyncio.get_running_loop().time() - self._last_status > 30
                    ):
                        await self.status(
                            "CONNECTED",
                            pending=len(rows),
                            subscription_id=rid,
                            recovery_scope="LIVE_ONLY_NO_HISTORICAL_PROOF",
                        )
                        self._last_status = asyncio.get_running_loop().time()
                    await asyncio.sleep(1)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    await self.status("RETRY_WAIT", error=str(exc)[:200], retry_seconds=10)
                    await asyncio.sleep(10)
        finally:
            for task in active.values():
                task.cancel()
            await asyncio.gather(*active.values(), return_exceptions=True)
