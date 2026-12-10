"""Small pressure view; stale telemetry is explicit and cannot erase pressure."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class SafetyLevel(StrEnum):
    NORMAL = "NORMAL"
    PRESSURE = "PRESSURE"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True)
class SafetySnapshot:
    level: SafetyLevel = SafetyLevel.NORMAL
    observed_at: float = 0.0
    reasons: tuple[str, ...] = ()
    stale: bool = False


class SafetyStateReader:
    """Remember the last pressure level without changing controller thresholds."""

    def __init__(self, path: Path | None, *, stale_after_seconds: float = 15.0) -> None:
        self.path = path
        self.stale_after_seconds = stale_after_seconds
        self._last = SafetySnapshot()

    def read(self) -> SafetySnapshot:
        if self.path is None:
            return SafetySnapshot()
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            observed_at = float(payload["observed_at"])
            stale = time.time() - observed_at > self.stale_after_seconds
            snapshot = SafetySnapshot(
                level=SafetyLevel(str(payload.get("level", "NORMAL"))),
                observed_at=observed_at,
                reasons=tuple(str(item) for item in payload.get("reasons", [])),
                stale=stale,
            )
            if not stale:
                self._last = snapshot
            elif self._last.level is not SafetyLevel.NORMAL:
                return SafetySnapshot(self._last.level, self._last.observed_at,
                                      self._last.reasons, stale=True)
            return snapshot
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return SafetySnapshot(self._last.level, self._last.observed_at,
                                  self._last.reasons, stale=True)
