"""Short single-owner writes, independent bounded reads and content preparation."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any
from weakref import WeakKeyDictionary

from .execution_capacity import sized

WRITE_ADMISSION = ContextVar("bus_write_admission", default=False)
WRITE_TIMINGS = ContextVar("bus_write_timings", default=None)


def acceptance_active():
    import os
    from datetime import datetime
    until=os.getenv('DOXAGENT_SOURCE_ACCEPTANCE_UNTIL')
    try:return bool(until and time.time()<datetime.fromisoformat(until).timestamp())
    except (ValueError,TypeError):return False


class WriteAdmissionBusy(Exception):
    """BEGIN failed before any mutation; safe to release the lane and retry."""


@dataclass
class _Lane:
    readers: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(sized(2, 8)))
    preparation: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(sized(2, 16)))
    waiting: list = field(default_factory=list)
    owner: tuple | None = None
    writer_executor: Any = None
    read_executor: Any = None
    prepare_executor: Any = None
    cpu_executor: Any = None
    cpu_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))
    sequence: int = 0
    urgent_streak: int = 0

    def _grant_next(self):
        if self.owner is not None:
            return
        self.waiting[:] = [ticket for ticket in self.waiting if not ticket[2].cancelled()]
        if not self.waiting:
            return
        ordinary = [ticket for ticket in self.waiting if ticket[0] > 0]
        best = min(ordinary if ordinary and self.urgent_streak >= 8 else self.waiting)
        self.waiting.remove(best)
        self.owner = best
        self.urgent_streak = self.urgent_streak + 1 if best[0] == 0 else 0
        best[2].set_result(None)

    @asynccontextmanager
    async def writer(self, priority):
        # All queue mutations run synchronously on this event loop. Wake only
        # the next owner; notify_all otherwise makes every queued poll rescan
        # the full queue on each short commit (quadratic scheduling work).
        self.sequence += 1
        ticket = (priority, self.sequence, asyncio.get_running_loop().create_future())
        self.waiting.append(ticket)
        self._grant_next()
        try:
            await ticket[2]
            yield
        finally:
            if ticket in self.waiting:
                self.waiting.remove(ticket)
            if self.owner is ticket:
                self.owner = None
            self._grant_next()


class StorageLane:
    def __init__(self, *, log_slow=True) -> None:
        self._lanes: WeakKeyDictionary = WeakKeyDictionary()
        self.metrics = Counter()
        self.log_slow = log_slow

    def _lane(self):
        from .execution_capacity import configure_loop
        configure_loop()
        loop = asyncio.get_running_loop()
        lane = self._lanes.get(loop)
        if lane is None:
            lane = self._lanes[loop] = _Lane()
        return lane

    @staticmethod
    async def _execute(operation, args, kwargs, *, metrics=None, cpu_metric=None, executor=None):
        cpu = [0.0]
        def run():
            started = time.thread_time()
            try:
                return operation(*args, **kwargs)
            finally:
                cpu[0] = time.thread_time()-started
        if executor is None:
            work = asyncio.create_task(asyncio.to_thread(run))
        else:
            from contextvars import copy_context
            work = asyncio.ensure_future(asyncio.get_running_loop().run_in_executor(executor, copy_context().run, run))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # Threads cannot be cancelled halfway through a commit/file publish.
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            await asyncio.gather(work, return_exceptions=True)
            raise
        finally:
            if metrics is not None:
                metrics['thread_cpu_s'] += cpu[0]
                if cpu_metric:
                    metrics[cpu_metric] += cpu[0]

    async def read(self, operation: Callable[..., Any], *args, **kwargs):
        """Caller supplies an operation-scoped read connection; no writer lock."""
        queued = time.monotonic()
        lane = self._lane()
        if lane.read_executor is None:
            from concurrent.futures import ThreadPoolExecutor
            lane.read_executor = ThreadPoolExecutor(max_workers=sized(2, 8), thread_name_prefix='bus-read')
        owner = getattr(operation, '__self__', None)
        if getattr(operation, '__name__', None) == 'read_only' and hasattr(owner, 'bus_read_only'):
            operation = owner.bus_read_only
        async with lane.readers:
            started = time.monotonic()
            self.metrics['read_queue_s'] += started - queued
            try:
                return await self._execute(operation, args, kwargs, metrics=self.metrics, cpu_metric="read_cpu_s", executor=lane.read_executor)
            finally:
                self.metrics['read_work_s'] += time.monotonic() - started
                self.metrics['read_calls'] += 1

    async def cpu(self, operation: Callable[..., Any], *args, **kwargs):
        lane = self._lane()
        if lane.cpu_executor is None:
            from concurrent.futures import ThreadPoolExecutor
            lane.cpu_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="bus-match")
        queued = time.monotonic()
        async with lane.cpu_slots:
            started = time.monotonic()
            self.metrics["cpu_queue_s"] += started-queued
            try:
                return await self._execute(operation,args,kwargs,metrics=self.metrics,cpu_metric="match_cpu_s",executor=lane.cpu_executor)
            finally:
                self.metrics["match_work_s"] += time.monotonic()-started
                self.metrics["match_calls"] += 1

    async def close(self):
        lane = self._lanes.get(asyncio.get_running_loop())
        if lane and lane.cpu_executor is not None:
            executor, lane.cpu_executor = lane.cpu_executor, None
            await asyncio.to_thread(executor.shutdown, wait=True)
        if lane and lane.writer_executor is not None:
            executor, lane.writer_executor = lane.writer_executor, None
            await asyncio.to_thread(executor.shutdown, wait=True)
        if lane and lane.prepare_executor is not None:
            executor, lane.prepare_executor = lane.prepare_executor, None
            await asyncio.to_thread(executor.shutdown, wait=True)
        if lane and lane.read_executor is not None:
            executor, lane.read_executor = lane.read_executor, None
            await asyncio.to_thread(executor.shutdown, wait=True)

    async def prepare(self, operation: Callable[..., Any], *args, **kwargs):
        queued = time.monotonic()
        lane = self._lane()
        if lane.prepare_executor is None:
            from concurrent.futures import ThreadPoolExecutor
            lane.prepare_executor = ThreadPoolExecutor(max_workers=sized(2,16), thread_name_prefix='bus-prepare')
        async with lane.preparation:
            started = time.monotonic()
            self.metrics['prepare_queue_s'] += started - queued
            try:
                return await self._execute(operation, args, kwargs, metrics=self.metrics, cpu_metric="prepare_cpu_s", executor=lane.prepare_executor)
            finally:
                self.metrics['prepare_work_s'] += time.monotonic() - started
                self.metrics['prepare_calls'] += 1
                elapsed=time.monotonic()-started
                if elapsed>.5 and self.metrics['sampled_prepare_slow']<100:
                    if acceptance_active():
                        self.metrics['sampled_prepare_slow']+=1
                        identity=args[0] if args and isinstance(args[0],dict) else {}
                        logging.getLogger(__name__).warning('bus_prepare_slow operation=%s queue_ms=%d work_ms=%d id=%s',
                            getattr(operation,'__qualname__',type(operation).__name__),int((started-queued)*1000),
                            int(elapsed*1000),identity.get('capture_id',identity.get('article_key','')))

    async def call(self, operation: Callable[..., Any], *args, _lane_priority=1, **kwargs):
        queued_at = time.monotonic()
        timings = {"begin_wait_ms": 0, "transaction_ms": 0, "commit_ms": 0}
        token = WRITE_ADMISSION.set(True)
        trace = WRITE_TIMINGS.set(timings)
        try:
            while True:
                try:
                    admission_at = time.monotonic()
                    async with self._lane().writer(_lane_priority):
                        started = time.monotonic()
                        timings['admitted_at'] = started
                        self.metrics["writer_queue_s"] += started-admission_at
                        try:
                            lane = self._lane()
                            if lane.writer_executor is None:
                                from concurrent.futures import ThreadPoolExecutor
                                lane.writer_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='bus-writer')
                            owner = getattr(operation, '__self__', None)
                            repository = owner if hasattr(owner, 'writer_work') else getattr(owner, 'bus', None)
                            if not hasattr(repository, 'writer_work') and args:
                                repository = getattr(args[0], 'bus', None)
                            if hasattr(repository, 'writer_work'):
                                return await self._execute(repository.writer_work, (operation, *args), kwargs,
                                    metrics=self.metrics, cpu_metric="writer_cpu_s", executor=lane.writer_executor)
                            return await self._execute(operation, args, kwargs, metrics=self.metrics,
                                cpu_metric="writer_cpu_s", executor=lane.writer_executor)
                        finally:
                            self.metrics["writer_attempts"] += 1
                            self.metrics["writer_work_s"] += time.monotonic()-started
                            elapsed, wait = time.monotonic() - started, started - queued_at
                            if self.log_slow and (elapsed >= 0.05 or wait >= 1):
                                logging.getLogger(__name__).warning(
                                    "bus_storage_slow operation=%s elapsed_ms=%s "
                                    "wait_ms=%s phases=%s",
                                    getattr(operation, "__qualname__", type(operation).__name__),
                                    round(elapsed * 1000),
                                    round(wait * 1000),
                                    timings,
                                )
                except WriteAdmissionBusy:
                    if time.monotonic() - queued_at >= 30:
                        raise
                    self.metrics["writer_backoff_count"] += 1
                    await asyncio.sleep(0.025)
        finally:
            for phase in ("begin_wait_ms", "transaction_ms", "commit_ms"):
                self.metrics[phase] += timings[phase]
            WRITE_ADMISSION.reset(token)
            WRITE_TIMINGS.reset(trace)
