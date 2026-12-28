"""A small pool of idle business fetch documents per physical identity.

Borrowing removes the page from the pool. Parallel commands use independent
temporary pages; no command waits for an anchor owned by a sibling.
"""

import asyncio
import logging
from dataclasses import dataclass


@dataclass
class FetchAnchor:
    lease: object
    page: object
    gate: object
    response: object
    revision: int
    egress_id: str
    created_at: float
    purpose: str = "CRAWLER"
    expiry: asyncio.Task | None = None
    lifecycle_task: asyncio.Task | None = None
    frozen: bool = False
    thawed: bool = False
    closed: bool = False


class FetchAnchors:
    def __init__(self, *, idle_seconds=90):
        self.idle_seconds = idle_seconds
        self.idle = {}

    async def take(self, identity, egress, *, purpose="CRAWLER", site_id=None, strategy_revision=None):
        bucket = self.idle.get(identity.identity_id, [])
        if not bucket:
            return None
        anchor = next((a for a in reversed(bucket) if a.purpose == purpose and (site_id is None or getattr(getattr(a.gate,"resolved",None),"site_id",None)==site_id)), None)
        if anchor is None:
            return None
        bucket.remove(anchor)
        if not bucket:
            self.idle.pop(identity.identity_id, None)
        try:
            anchor.expiry.cancel()
            if anchor.lifecycle_task:
                await anchor.lifecycle_task
            if anchor.closed:return None
            if (
                (strategy_revision is not None and getattr(getattr(anchor.gate,"resolved",None),"strategy_revision",None)!=strategy_revision)
                or anchor.revision != identity.revision
                or anchor.egress_id != egress.egress_id
                or anchor.page.is_closed()
                or anchor.gate.blocked
            ):
                await self._close(anchor)
                return await self.take(identity, egress, purpose=purpose, site_id=site_id,
                                       strategy_revision=strategy_revision)
            if anchor.frozen:
                if not await self._lifecycle(anchor, 'active'):
                    await self._close(anchor)
                    return await self.take(identity, egress, purpose=purpose, site_id=site_id,
                                           strategy_revision=strategy_revision)
                anchor.thawed = True
            return anchor
        except BaseException:
            await asyncio.shield(self._close(anchor))
            raise

    @staticmethod
    async def _lifecycle(anchor, state):
        # Verified business pages only. Freezing an idle background document stops
        # ad/script CPU; cookies, profile, page URL and network identity stay intact.
        context = getattr(anchor.page, 'context', None)
        if context is None or not hasattr(context, 'new_cdp_session'):
            return False
        session = None
        try:
            async with asyncio.timeout(1):
                session = await context.new_cdp_session(anchor.page)
                await session.send('Page.setWebLifecycleState', {'state':state})
                anchor.frozen = state == 'frozen'
                return True
        except Exception:
            return False
        finally:
            if session is not None:
                try:
                    async with asyncio.timeout(1):
                        await session.detach()
                except Exception:
                    pass

    def put(self, identity, anchor, *, freeze=None, limit=None):
        site = getattr(getattr(anchor.gate, "resolved", None), "site_id", None)
        if freeze is None:
            freeze = site in {"barrons", "investorshub", "investing"}
        if site == "reuters":
            freeze = False
        bucket = self.idle.setdefault(identity.identity_id, [])
        limit = limit or identity.access.max_concurrency
        if sum(a.purpose == anchor.purpose for a in bucket) >= limit:
            return False
        bucket.append(anchor)
        if freeze:
            async def freeze_or_close():
                # Failure of an optional CPU optimization does not invalidate a
                # successful warm business document or justify another cold visit.
                await self._lifecycle(anchor,'frozen')
            anchor.lifecycle_task = asyncio.create_task(freeze_or_close())
        anchor.expiry = asyncio.create_task(self._expire(identity.identity_id, anchor))
        return True

    async def _expire(self, key, anchor):
        await asyncio.sleep(600 if anchor.purpose == "BODY" else getattr(anchor.page, "_doxagent_idle_seconds", self.idle_seconds))
        bucket = self.idle.get(key, [])
        if anchor in bucket:
            bucket.remove(anchor)
            if not bucket:
                self.idle.pop(key, None)
            try:
                await self._close(anchor)
            except Exception:
                logging.getLogger(__name__).exception("fetch anchor close failed identity=%s", key)

    async def release_idle_body(self):
        """Free one actual lease under page/process pressure, never a borrowed page."""
        candidates = [(a.created_at, key, a) for key, bucket in self.idle.items()
                      for a in bucket if a.purpose == "BODY"]
        if not candidates:
            return False
        _, key, anchor = min(candidates, key=lambda item: item[0])
        bucket = self.idle[key]
        bucket.remove(anchor)
        if not bucket:
            self.idle.pop(key, None)
        anchor.expiry.cancel()
        try:
            await asyncio.gather(anchor.expiry, return_exceptions=True)
        finally:
            await asyncio.shield(self._close(anchor))
        return True

    @staticmethod
    async def _close(anchor):
        if anchor.closed:return
        if anchor.lifecycle_task and not anchor.lifecycle_task.done():
            anchor.lifecycle_task.cancel()
            await asyncio.gather(anchor.lifecycle_task, return_exceptions=True)
        await anchor.lease.__aexit__(None, None, None)
        if not hasattr(anchor.lease, "on_closed"):
            await anchor.gate.close()
        anchor.closed = True

    async def close(self, identity_id=None):
        for key, bucket in tuple(self.idle.items()):
            if identity_id is not None and key != identity_id:
                continue
            self.idle.pop(key)
            for anchor in bucket:
                anchor.expiry.cancel()
                await asyncio.gather(anchor.expiry, return_exceptions=True)
                await self._close(anchor)
