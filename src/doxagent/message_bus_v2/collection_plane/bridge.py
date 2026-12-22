"""At-least-once delta delivery, fenced by a Bus-owned atomic acceptance key."""

from __future__ import annotations

import asyncio
import json
import logging

from ..admission import AdmissionContext
from ..schema import RawMessageInput, utc_now
from ..storage_lane import acceptance_active
from .store import consumer_store, path_for

log = logging.getLogger(__name__)


class CaptureBridge:
    def __init__(self, bus, *, store=None):
        self.bus, self.repo = bus, bus.repository
        self._owns_store = store is None
        self.store = store or consumer_store(path_for(self.repo.path))
        self.task = None
        self.stopping = False
        self._active = {}

    def start(self):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())

    def prepare(self, row):
        if row.get('_prepare_queued_at'):
            row['_prepare_started_at']=utc_now().isoformat()
        with self.repo.connection_scope(readonly=True):
            return self._prepare(row)

    def _prepare(self, row):
        from ..live import LiveQueue
        if self.bus.live_queue is None:
            self.bus.live_queue = LiveQueue(self.bus)
        payload = json.loads(row["payload"])
        source_id = payload.get("source_id") or payload["source"]["source_id"]
        source = self.repo.get_source(source_id)
        if source is None:
            raise ValueError("captured source is missing")
        source = source.model_copy(update={"delivery_mode": payload.get("delivery_mode", "production")})
        targets = payload.get("targets")
        if targets is None:
            targets = [
                {"binding_id":t["binding"]["binding_id"],"ticker":t["binding"]["ticker"],
                 "terms_revision":t["terms_revision"]}
                for t in payload.get("distribution",{}).get("roster",[])]
            if not targets:
                binding = payload["binding"]
                targets = [{"binding_id":binding["binding_id"],"ticker":binding["ticker"],"terms_revision":0}]
        messages = [RawMessageInput.model_validate(m).model_copy(update={"metadata":{
            **m.get("metadata",{}),"acquisition_committed_at":row["committed_at"],
            "pipeline_trace":{**m.get("metadata",{}).get("pipeline_trace",{}),
                "capture_id":row["capture_id"],"listing_received_at":row["observed_at"],
                "poll_due_at":row.get("poll_due_at"),
                "capture_committed_at":row["committed_at"],
                **{"bridge"+k:row[k] for k in ("_prepare_queued_at","_prepare_started_at") if row.get(k)}}}}) for m in payload["result"]["messages"]]
        from ..schema import PollResult
        if source_id == 'sec_latest_filings':
            from ..sec_edgar.latest import prepare_ingress
            return prepare_ingress(self.repo,self.bus.live_queue.repository,source,targets,messages,
                observed_at=row['observed_at'],unit=row['unit'],
                admission=AdmissionContext.model_validate(payload['admission']))
        from ..google_news_rules import filter_google_news_result
        filtered = filter_google_news_result(source_id, PollResult(messages=messages))
        messages = self.bus.hidden_news_policy.apply(source_id, filtered).messages
        return self.bus.live_queue.repository.prepare_input(source,
            [(t["binding_id"],t["ticker"],t.get("terms_revision",0)) for t in targets],messages,
            observed_at=row["observed_at"],unit=row["unit"],
            bootstrap=payload.get("bootstrap",False) if not source.acquisition_mode.shared_distribution else False,
            admission=AdmissionContext.model_validate(payload["admission"]))

    def commit(self, row, prepared):
        return self.bus.live_queue.repository.accept(prepared,capture_id=row["capture_id"])

    async def deliver(self, row):
        try:
            if acceptance_active():
                row['_prepare_queued_at']=utc_now().isoformat()
            # Concurrent members can invalidate a prepared wire snapshot. Retry
            # that optimistic race immediately, within the existing 16-capture
            # concurrency bound; it is not a network/source failure requiring
            # the acquisition store's two-second backoff. No ACK before commit.
            for attempt in range(16):
                prepared = await self.bus.storage.prepare(self.prepare, row)
                try:
                    await self.bus.storage.call(self.commit, row, prepared, _lane_priority=0)
                    break
                except RuntimeError as exc:
                    if str(exc) != 'wire_story_snapshot_changed' or attempt == 15:
                        raise
                    await asyncio.sleep(0)
            await asyncio.to_thread(self.store.acknowledge, row["capture_id"])
        except Exception as exc:
            log.warning(
                "collection delta awaiting admission capture=%s reason=%s",
                row["capture_id"],
                type(exc).__name__,
            )
            await asyncio.to_thread(self.store.retry, row["capture_id"], exc)

    async def once(self):
        rows = await asyncio.to_thread(self.store.pending, limit=8)
        await asyncio.gather(*(self.deliver(row) for row in rows))
        return len(rows)

    async def run(self):
        try:
            while not self.stopping:
                for key, task in tuple(self._active.items()):
                    if task.done():
                        self._active.pop(key)
                        if not task.cancelled():
                            task.exception()
                if len(self._active) < 16:
                    try:
                        rows = await asyncio.to_thread(self.store.pending,
                            limit=16-len(self._active), exclude=tuple(self._active))
                    except Exception:
                        log.exception('bridge pending retry')
                        rows = []
                    for row in rows:
                        key = row['capture_id']
                        if key not in self._active:
                            self._active[key] = asyncio.create_task(self.deliver(row))
                if self._active:
                    await asyncio.wait(self._active.values(),timeout=.25,return_when=asyncio.FIRST_COMPLETED)
                else:
                    await asyncio.sleep(.25)
        finally:
            for task in self._active.values():
                task.cancel()
            await asyncio.gather(*self._active.values(),return_exceptions=True)

    async def close(self):
        self.stopping = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self._owns_store:
            self.store.close()
