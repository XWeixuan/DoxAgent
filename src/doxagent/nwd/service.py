"""Concurrent async strategy tasks on the existing W3 loop; no per-ticker runtime."""

import asyncio
import logging
import time
from datetime import UTC, datetime

from doxagent.message_bus_v2.schema import RawMessageInput

from . import CONSUMER, SCOPE
from .repository import TERMINAL
from .schema import Publication

log = logging.getLogger(__name__)


class NwdService:
    def __init__(self, repository, bus, models, clock=None, liquidity=None):
        self.repository, self.bus, self.models = repository, bus, models
        self.clock = clock or (lambda: datetime.now(UTC))
        self.liquidity = liquidity
        self.active = {}
        self.pumping = False
        self.closed = False
        self._next_wake = 0.0
        self._pump_task = None
        self.queued = False
        self._warm_task = None
        self._warm_tier = None
        self._ack_retry = {}

    def wake(self, loop):
        if (
            not self.closed
            and not self.pumping
            and not self.queued
            and time.monotonic() >= self._next_wake
        ):
            self.queued = True
            loop.call_soon_threadsafe(self._start_tick)

    def _start_tick(self):
        if not self.pumping and not self.closed and time.monotonic() >= self._next_wake:
            self.pumping = True
            self._pump_task = asyncio.create_task(self.tick())
        self.queued = False

    async def tick(self):
        try:
            config = await asyncio.to_thread(self.repository.config)
            from .bus import reconcile

            await asyncio.to_thread(reconcile, self.repository, self.bus.repository, config)
            if not config.enabled:
                self._next_wake = time.monotonic() + 2
                for identity in await asyncio.to_thread(self.repository.pending):
                    if identity in self.active:
                        continue
                    case = await asyncio.to_thread(self.repository.detail, identity)
                    if case["status"] not in TERMINAL:
                        await self.transition(
                            case, "CANCELLED", ack_pending=bool(case.get("worker_job_id"))
                        )
                    if case.get("worker_job_id") or case.get("w3_receipt"):
                        if time.monotonic() >= self._ack_retry.get(identity, 0):
                            await self.acknowledge(case)
                return
            if self._warm_tier != config.service_tier and hasattr(self.models, "warm"):
                if self._warm_task is None or self._warm_task.done():
                    self._warm_tier = config.service_tier
                    self._warm_task = asyncio.create_task(self._warm(config.service_tier))
            offset = await asyncio.to_thread(
                self.repository.journal.get, "nwd_consumer", "offset", 0
            )
            items = await asyncio.to_thread(
                self.bus.repository.read_stream, SCOPE, after_offset=offset, limit=32
            )
            for stream in items:
                for member in stream.members:
                    md = member.metadata.get("nwd")
                    if not md:
                        continue
                    data = member.model_dump(mode="json")
                    message = RawMessageInput.model_validate(
                        {
                            "raw_payload": {},
                            **{k: v for k, v in data.items() if k in RawMessageInput.model_fields},
                        }
                    )
                    await asyncio.to_thread(
                        self.repository.accept,
                        message,
                        member.source_id,
                        md["candidates"],
                        md["publication"],
                        stream.item.stream_item_id + ":" + str(member.member_index),
                        md["epoch"],
                    )
                # R1 is durable before the independently committed Bus ACK.
                await asyncio.to_thread(
                    self.repository.journal.set, "nwd_consumer", "offset", stream.item.stream_offset
                )
                await asyncio.to_thread(
                    self.bus.repository.commit_consumer_offset,
                    CONSUMER,
                    SCOPE,
                    stream.item.stream_offset,
                )
            for identity in await asyncio.to_thread(self.repository.pending):
                if identity not in self.active:
                    if time.monotonic() < self._ack_retry.get(identity, 0):
                        continue
                    case = await asyncio.to_thread(self.repository.detail, identity)
                    if case.get("retry_at", 0) > time.time():
                        continue
                    task = asyncio.create_task(self.process(case))
                    self.active[case["case_id"]] = task
                    task.add_done_callback(
                        lambda _, key=case["case_id"]: self.active.pop(key, None)
                    )
        except Exception:
            log.exception("NWD tick deferred; ordinary Runtime is unaffected")
        finally:
            self.pumping = False

    async def transition(self, case, status, **updates):
        result = await asyncio.to_thread(
            self.repository.transition, case["case_id"], status, **updates
        )
        case.update(status=result, **updates)
        return result

    async def _warm(self, tier):
        try:
            await self.models.warm(tier)
        except Exception:
            log.exception("NWD root warm-up failed; Case recovery retains the same job identity")

    async def fresh(self, case):
        reason = Publication.model_validate(case["publication"]).admission(
            self.clock(), case.get("freshness_seconds", 60)
        )
        if reason:
            await self.transition(case, "EXPIRED", error=reason)
            return False
        return True

    async def process(self, case):
        try:
            if case["status"] in TERMINAL:
                await self.acknowledge(case)
                return
            if case["status"].startswith("W4N"):
                if not await self.fresh(case):
                    return
                if await self.transition(case, "W4N_RUNNING") == "CANCELLED":
                    return
                result, receipt = await self.models.w4n(case)
                status = "W3_PENDING" if result["decision"] == "PASS" else "DROPPED"
                actual = await self.transition(
                    case,
                    status,
                    w4n_result=result,
                    w4n_receipt=receipt,
                    target_ticker=result["target_ticker"],
                )
                if actual in TERMINAL:
                    return
            if case["status"] == "W3_PENDING" and not await self.fresh(case):
                return
            recovered = case["status"] == "W3_RUNNING"
            job_id = (
                self.models.trade_job_id(case) if hasattr(self.models, "trade_job_id") else None
            )
            if await self.transition(case, "W3_RUNNING", worker_job_id=job_id) == "CANCELLED":
                return

            async def dispatch():
                config = await asyncio.to_thread(self.repository.config)
                if not config.enabled or case["epoch"] != config.epoch:
                    await self.transition(case, "CANCELLED")
                    return False
                return recovered or await self.fresh(case)

            result, receipt = await self.models.w3(case, dispatch)
            if result is None:
                return
            status = "NO_TRADE" if result["decision"] == "NO_TRADE" else "INTENT_RECORDED"
            updates = dict(w3_result=result, w3_receipt=receipt)
            if self.liquidity is not None:
                try:
                    updates["liquidity"] = self.liquidity.lookup(
                        case["target_ticker"],
                        case["publication"]["lower"],
                        self.clock(),
                        case.get("universe"),
                        full=status == "INTENT_RECORDED",
                    )
                except Exception:
                    updates["liquidity"] = {"status": "UNKNOWN", "reasons": ["LOOKUP_ERROR"]}
            await self.transition(case, status, **updates)
            case["w3_receipt"] = receipt
            await self.acknowledge(case)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # A completed decision is immutable, including after a lost ACK.
            current = await asyncio.to_thread(self.repository.detail, case["case_id"])
            if current and current["status"] not in TERMINAL:
                if "NWD_INPUT_EXPIRED" in str(exc):
                    await self.transition(case, "EXPIRED", error=str(exc)[:1000])
                    return
                count = current.get("attempts", 0) + 1
                await self.transition(
                    case,
                    current["status"] if count < 2 else "FAILED",
                    error=str(exc)[:1000],
                    attempts=count,
                    retry_at=time.time() + 1,
                )

    async def acknowledge(self, case):
        receipt = case.get("w3_receipt") or {}
        job_id = receipt.get("job_id") or case.get("worker_job_id")
        if not job_id:
            return
        identity = case["case_id"]
        self._ack_retry[identity] = time.monotonic() + 5
        lookup = getattr(self.models.worker, "lookup_job_id", None)
        job = await lookup(job_id) if lookup else None
        if job and job.status in {"queued", "running"}:
            return
        if job is not None or lookup is None:
            await self.models.worker.acknowledge_job(job_id, release_resident=True)
        await asyncio.to_thread(self.repository.acknowledge, identity)
        self._ack_retry.pop(identity, None)

    async def close(self):
        self.closed = True
        if self.liquidity is not None:
            self.liquidity.close()
        tasks = list(self.active.values())
        if self._warm_task and not self._warm_task.done():
            tasks.append(self._warm_task)
        if self._pump_task and not self._pump_task.done():
            tasks.append(self._pump_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        close = getattr(self.models, "close", None)
        if close:
            await asyncio.to_thread(close)
