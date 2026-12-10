"""Worker-local cold-start admission. Never limits running model turns."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from pathlib import Path

_scope = ContextVar("startup_scope", default=None)


@contextmanager
def startup_scope(*, key, priority=0, deadline=None, progress=None, realtime=False, o2=False):
    token = _scope.set(
        dict(key=key, priority=priority, deadline=deadline, progress=progress, realtime=realtime, o2=o2)
    )
    try:
        yield
    finally:
        _scope.reset(token)


async def progress(stage, **values):
    scope = _scope.get() or {}
    callback = scope.get("progress")
    if callback:
        import inspect

        result = callback(stage, **values)
        if inspect.isawaitable(result):
            await result


def remaining(limit):
    deadline = (_scope.get() or {}).get("deadline")
    return max(0.001, min(limit, deadline - time.time())) if deadline else limit


class PriorityGate:
    def __init__(self, max_pending=10000):
        self.max_pending = max_pending
        self.condition = asyncio.Condition()
        self.waiters = []
        self.sequence = 0
        self.active = False
        self._owner = None
        self._owner_since = None
        self._owner_label = None

    def snapshot(self):
        return {
            "condition_locked": self.condition.locked(),
            "queued": len(self.waiters),
            "oldest_wait_seconds": max(
                (time.monotonic() - entry[2] for entry in self.waiters), default=0.0
            ),
            "owner_alive": self._owner is not None and not self._owner.done(),
            "owner_label": self._owner_label,
            "held_seconds": (
                max(0.0, time.monotonic() - self._owner_since)
                if self._owner_since is not None
                else None
            ),
        }

    @asynccontextmanager
    async def acquire(
        self, priority=0, allowed=lambda: True, timeout=180, label=None, bypass=lambda: False
    ):
        rank = priority if callable(priority) else lambda: priority
        owner = asyncio.current_task()
        admitted = False
        from doxagent.w3_timing import mark

        started = time.monotonic()
        mark("cold.admission_wait", label=label, priority=rank())
        try:
            # The initial lock acquisition is part of the admission budget too.
            async with asyncio.timeout(timeout):
                async with self.condition:
                    if len(self.waiters) >= self.max_pending:
                        raise RuntimeError("startup admission queue full; retry original operation")
                    self.sequence += 1
                    entry = (rank, self.sequence, time.monotonic(), allowed)
                    self.waiters.append(entry)
                    try:
                        while not bypass() and (
                            self.active
                            or not allowed()
                            or min(
                                (waiter for waiter in self.waiters
                                 if waiter is entry or waiter[3]()),
                                key=lambda waiter: (waiter[0](), waiter[1]),
                            ) is not entry
                        ):
                            try:
                                # Condition owns the current task's lock. A wait_for
                                # child can outlive a repeatedly cancelled parent.
                                async with asyncio.timeout(0.25):
                                    await self.condition.wait()
                            except TimeoutError:
                                pass
                        if not bypass():
                            self.active = admitted = True
                            self._owner = owner
                            self._owner_since = time.monotonic()
                            self._owner_label = label
                    finally:
                        self.waiters.remove(entry)
                        self.condition.notify_all()
            mark("cold.admitted", label=label, wait_ms=round((time.monotonic()-started)*1000, 3),
                 bypassed=not admitted)
            yield
        finally:
            if admitted and self._owner is owner:
                # Ownership release must precede every await. Notification may be
                # cancelled; waiters already recheck admission every 250ms.
                self.active = False
                self._owner = self._owner_since = self._owner_label = None
                async with self.condition:
                    self.condition.notify_all()


class StartupAdmission:
    def __init__(self, safety=None, handshake=None):
        self.cold = PriorityGate()
        self.handshake = handshake or asyncio.Semaphore(3)
        self.safety = safety
        self.startup_pressure = False
        self._sample_at = 0.0
        self._healthy_at = None
        self.quarantined = set()

    def memory_level(self):
        if self.safety:
            level = self.safety.read().level
            return getattr(level, "value", level)
        return "NORMAL"

    def allow_baseline(self):
        """One background builder may refill useful stock without CPU hysteresis."""
        if self.quarantined:
            return False
        if not self.safety:
            return True
        snapshot = self.safety.read()
        if getattr(snapshot, 'stale', False):
            return False  # Speculative resident inventory only.
        level = getattr(snapshot.level, "value", snapshot.level)
        if level == "CRITICAL":
            return False
        if level == "NORMAL":
            return True
        # Do not create additional residents during real aggregate/host shortage.
        return not any(reason in {"low_available_with_pressure", "cgroup_high_with_pressure",
                                  "cgroup_near_hard_boundary", "host_available_critical"}
                       for reason in snapshot.reasons)

    def allow_speculation(self, *, required_work=False):
        if self.safety and getattr(self.safety.read(), 'stale', False) and not required_work:
            return False
        if self.memory_level() != "NORMAL":
            return False
        now = time.monotonic()
        if now - self._sample_at >= 1:
            self._sample_at = now
            try:

                def psi(kind):
                    line = Path("/proc/pressure", kind).read_text().splitlines()[0]
                    return float(dict(x.split("=") for x in line.split()[1:])["avg10"])

                cpu, io = psi("cpu"), psi("io")
                if cpu >= 80 or io >= 30:
                    self.startup_pressure, self._healthy_at = True, None
                elif cpu < 60 and io < 15:
                    self._healthy_at = self._healthy_at or now
                    if now - self._healthy_at >= 10:
                        self.startup_pressure = False
                else:
                    self._healthy_at = None
            except (OSError, ValueError, IndexError, KeyError):
                self.startup_pressure = False
        return not self.startup_pressure

    @asynccontextmanager
    async def boot(self, *, priority=None):
        scope = _scope.get() or {}
        realtime = scope.get("realtime", False)
        if realtime() if callable(realtime) else realtime:
            yield
            return
        rank = priority if priority is not None else scope.get("priority", 0)
        rank = (
            rank
            if callable(rank)
            else lambda: priority if priority is not None else scope.get("priority", 0)
        )
        await progress("WAIT_BOOT_SLOT")
        async with self.cold.acquire(
            rank,
            lambda: (
                not self.quarantined
                and self.memory_level() != "CRITICAL"
                and (rank() == 0 or (self.allow_baseline() if str(scope.get("key", "")).startswith("w3-slot-fork:") else self.allow_speculation(required_work=bool(scope.get('o2')))))
            ),
            remaining(180),
            label=scope.get("key"),
            bypass=lambda: realtime() if callable(realtime) else realtime,
        ):
            yield

    @asynccontextmanager
    async def handshake_for(self):
        realtime = (_scope.get() or {}).get("realtime", False)
        acquired = False
        try:
            while not (realtime() if callable(realtime) else realtime):
                try:
                    async with asyncio.timeout(0.25):
                        await self.handshake.acquire()
                    acquired = True
                    break
                except TimeoutError:
                    pass
            yield
        finally:
            if acquired:
                self.handshake.release()
