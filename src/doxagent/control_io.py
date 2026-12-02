"""Database-scoped short-write owners and cancellation-safe blocking I/O.

Only SQL/immutable publication units belong here. No automatic callback retries.
"""

from __future__ import annotations

import asyncio
import contextvars
import itertools
import os
import queue
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from pathlib import Path

SHORT_WRITE = contextvars.ContextVar("short_sql_write", default=False)


@contextmanager
def short_write():
    """Mark a short SQL unit without changing its FIFO admission order.

    This marks the caller; it acquires no lock and cannot hold one over I/O.
    """
    token = SHORT_WRITE.set(True)
    try:
        yield
    finally:
        SHORT_WRITE.reset(token)

_registry_lock = threading.Lock()
_owners = {}
_locks = {}


class _WriteLock:
    """Reentrant FIFO SQL mutex; no producer can continually barge ahead.

    RLock permits arriving writers to repeatedly barge ahead of older waiters.
    Wake one eligible waiter, not every
    blocked Case, and never interrupt the current transaction.
    """

    def __init__(self):
        self._guard = threading.Lock()
        self._owner = None
        self._depth = 0
        self._sequence = itertools.count()
        self._waiters = []

    def _wake(self):
        if self._owner is None and self._waiters:
            min(self._waiters, key=lambda w: w[:2])[2].set()

    def acquire(self, blocking=True, timeout=-1):
        ident = threading.get_ident()
        with self._guard:
            if self._owner == ident:
                self._depth += 1
                return True
            if self._owner is None and not self._waiters:
                self._owner, self._depth = ident, 1
                return True
            if not blocking or timeout == 0:
                return False
            waiter = (0, next(self._sequence), threading.Event())
            self._waiters.append(waiter)
            self._wake()
        deadline = time.monotonic() + timeout if timeout >= 0 else None
        acquired = False
        try:
            while waiter[2].wait(None if deadline is None else max(0, deadline - time.monotonic())):
                with self._guard:
                    waiter[2].clear()
                    if self._owner is None and min(self._waiters, key=lambda w: w[:2]) is waiter:
                        self._waiters.remove(waiter)
                        self._owner, self._depth = ident, 1
                        acquired = True
                        return True
            return False
        finally:
            if not acquired:
                with self._guard:
                    self._waiters.remove(waiter)
                    self._wake()

    def release(self):
        with self._guard:
            if self._owner != threading.get_ident():
                raise RuntimeError('cannot release un-acquired write lock')
            self._depth -= 1
            if not self._depth:
                self._owner = None
                self._wake()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()


def database_key(path):
    return os.path.normcase(str(Path(path).resolve()))


def write_lock(path):
    key = database_key(path)
    with _registry_lock:
        return _locks.setdefault(key, _WriteLock())


class _Owner:
    def __init__(self, key):
        self.queue = queue.PriorityQueue(maxsize=128)
        self.sequence = itertools.count()
        self.thread = threading.Thread(
            target=self.run, name="short-write-" + Path(key).stem, daemon=True
        )
        self.thread.start()

    def run(self):
        while True:
            _, _, future, context, function, args, kwargs, submitted = self.queue.get()
            try:
                if future.set_running_or_notify_cancel():
                    try:

                        def owned_call():
                            from doxagent.w3_timing import span
                            executed = time.monotonic()
                            token = SHORT_WRITE.set(True)
                            try:
                                with span("io.write", queued_ms=round((time.monotonic()-submitted)*1000,3),
                                          operation=getattr(function,'__qualname__',type(function).__name__)):
                                    return function(*args, **kwargs)
                            finally:
                                future.execution_seconds = time.monotonic() - executed
                                SHORT_WRITE.reset(token)

                        future.set_result(context.run(owned_call))
                    except BaseException as exc:
                        future.set_exception(exc)
            finally:
                self.queue.task_done()


async def settled(awaitable):
    task = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        await asyncio.gather(task, return_exceptions=True)
        raise


async def read_io(function, *args, **kwargs):
    submitted = time.monotonic()
    def call():
        from doxagent.w3_timing import span
        with span('io.read', queued_ms=round((time.monotonic()-submitted)*1000,3),
                  operation=getattr(function,'__qualname__',type(function).__name__)):
            return function(*args, **kwargs)
    return await settled(asyncio.to_thread(call))


async def write_io(path, function, *args, priority=1, retry=False, **kwargs):
    key = database_key(path)
    with _registry_lock:
        owner = _owners.get(key)
        if owner is None:
            owner = _owners[key] = _Owner(key)
    remaining = 30.0
    while True:
        future = Future()
        try:
            owner.queue.put_nowait(
                (
                    0,  # SQL admission is FIFO; Job execution priorities are separate.
                    next(owner.sequence),
                    future,
                    contextvars.copy_context(),
                    function,
                    args,
                    kwargs,
                    time.monotonic(),
                )
            )
        except queue.Full as exc:
            from doxagent.message_bus_v2.storage_lane import WriteAdmissionBusy

            raise WriteAdmissionBusy("short-write queue full: " + Path(key).name) from exc
        try:
            return await settled(asyncio.wrap_future(future))
        except Exception as exc:
            from doxagent.persistent_runtime_v2.journal import is_sqlite_contention

            remaining -= getattr(future, "execution_seconds", 0)
            if not retry or not is_sqlite_contention(exc) or remaining <= 0.025:
                raise
            # Only explicitly rollback-safe SQL callbacks opt in. The physical
            # owner/slot is already released; never sleep inside that queue.
            from doxagent.w3_timing import span
            with span('io.write_retry_delay'):
                began = time.monotonic()
                await asyncio.sleep(0.025)
                remaining -= time.monotonic() - began


def write_io_sync(path, function, *args, retry=False, **kwargs):
    """Use the existing SQL owner directly from a synchronous business owner."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError("synchronous SQL wait on an event loop")
    key = database_key(path)
    with _registry_lock:
        owner = _owners.get(key)
        if owner is None:
            owner = _owners[key] = _Owner(key)
    if threading.current_thread() is owner.thread:
        raise RuntimeError("SQL owner cannot wait on itself")
    remaining = 30.0
    while True:
        future = Future()
        try:
            owner.queue.put_nowait((0, next(owner.sequence), future, contextvars.copy_context(),
                                    function, args, kwargs, time.monotonic()))
        except queue.Full as exc:
            from doxagent.message_bus_v2.storage_lane import WriteAdmissionBusy
            raise WriteAdmissionBusy("short-write queue full: " + Path(key).name) from exc
        try:
            return future.result()
        except Exception as exc:
            from doxagent.persistent_runtime_v2.journal import is_sqlite_contention
            remaining -= getattr(future, "execution_seconds", 0)
            if not retry or not is_sqlite_contention(exc) or remaining <= .025:
                raise
            began = time.monotonic()
            time.sleep(.025)
            remaining -= time.monotonic() - began


async def loop_watch(state, *, interval=1.0):
    """Keep scalar lag diagnostics only; no per-tick database writes."""
    loop = asyncio.get_running_loop()
    while True:
        due = loop.time() + interval
        await asyncio.sleep(interval)
        lag = max(0.0, loop.time() - due) * 1000
        state.update(
            current_ms=round(lag, 2),
            max_ms=max(state.get("max_ms", 0), round(lag, 2)),
            over_250ms=state.get("over_250ms", 0) + int(lag > 250),
        )


_diagnostics = queue.Queue(maxsize=256)
_diagnostic_thread = None
_diagnostic_dropped = 0
_diagnostic_failed = 0


def diagnostic_call(function, *args, **kwargs):
    """Reuse the bounded diagnostic drain; never block or retry business work."""
    global _diagnostic_thread, _diagnostic_dropped
    import logging

    with _registry_lock:
        if _diagnostic_thread is None:

            def drain():
                global _diagnostic_failed
                while True:
                    callback, values, options = _diagnostics.get()
                    try:
                        callback(*values, **options)
                    except Exception:
                        _diagnostic_failed += 1
                    finally:
                        _diagnostics.task_done()

            _diagnostic_thread = threading.Thread(
                target=drain, name="runtime-diagnostics", daemon=True
            )
            try:
                _diagnostic_thread.start()
            except RuntimeError:
                _diagnostic_thread = None
                _diagnostic_dropped += 1
                return
    try:
        _diagnostics.put_nowait((function, args, kwargs))
    except queue.Full:
        _diagnostic_dropped += 1


def diagnostic_warning(name, message, *args):
    import logging
    diagnostic_call(logging.getLogger(name).warning, message, *args)


def diagnostic_status():
    return dict(queued=_diagnostics.qsize(), dropped=_diagnostic_dropped, failed=_diagnostic_failed)
