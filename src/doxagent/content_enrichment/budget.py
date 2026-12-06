"""Task-local first-BODY accounting; persisted only with existing task writes."""

from __future__ import annotations

import time
from contextvars import ContextVar
from contextlib import contextmanager

CURRENT: ContextVar[ExecutionBudget | None] = ContextVar("first_body_budget", default=None)
STAGE_CAP = ContextVar("body_stage_execution_cap", default=None)


class ExecutionBudget:
    def __init__(self, spent_ms=0):
        self.started = time.monotonic()
        self.prior = spent_ms
        self.excluded = 0.0
        self._pause_depth = 0
        self._pause_at = None
        self.charged = 0.0
        self.timer = None
        self.wall_deadline = None
        self.finished_spent = None
        self.stage_checkpoint = None

    @property
    def spent_ms(self):
        if self.finished_spent is not None:
            return self.finished_spent
        end = self._pause_at if self._pause_at is not None else time.monotonic()
        return self.prior + max(
            0, round((end - self.started - self.excluded + self.charged) * 1000)
        )

    @property
    def remaining(self):
        return max(0.0, (90000 - self.spent_ms) / 1000)

    def attach(self, timer, wall_deadline):
        self.timer, self.wall_deadline = timer, wall_deadline
        self._reschedule()

    def _reschedule(self):
        if self.timer is not None and not self.timer.expired():
            deadline = None if self.finished_spent is not None else self.wall_deadline
            if deadline is not None and self._pause_at is None:
                deadline = min(deadline, time.monotonic() + self.remaining)
            self.timer.reschedule(deadline)

    def finish_network(self):
        if self.finished_spent is None:
            self.finished_spent = self.spent_ms
            self._reschedule()

    def charge(self, seconds):
        self.charged += max(0.0, seconds)
        self._reschedule()

    def exclude_wait(self, seconds):
        self.excluded += max(0.0, seconds)

    @contextmanager
    def waiting(self):
        if not self._pause_depth:
            self._pause_at = time.monotonic()
            self._reschedule()
        self._pause_depth += 1
        try:
            yield
        finally:
            self._pause_depth -= 1
            if not self._pause_depth:
                self.excluded += time.monotonic() - self._pause_at
                self._pause_at = None
                self._reschedule()

    @contextmanager
    def executing(self, cap, kind):
        """Called after a real local permit; sampled by the existing lease pulse."""
        from datetime import datetime, UTC

        previous = self.stage_checkpoint
        self.stage_checkpoint = dict(
            started_at=datetime.now(UTC).isoformat(),
            spent_at_start=self.spent_ms,
            cap_ms=max(0, min(round(cap * 1000), round(self.remaining * 1000))),
            kind=kind,
        )
        try:
            yield
        finally:
            self.stage_checkpoint = previous


def recovery_spent(spent, checkpoint):
    """Lost execution receipt: bound the proven running phase, never a claim/queue."""
    if checkpoint:
        return max(spent, min(90000, int(checkpoint["spent_at_start"]) + int(checkpoint["cap_ms"])))
    return spent
