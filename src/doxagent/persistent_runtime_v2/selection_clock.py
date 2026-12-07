"""Selection deadline is anchored to the scheduled freeze, never to a retry."""

from datetime import datetime, timedelta
from typing import Any


class SelectionDeferred(Exception):
    """The frozen decision is ready; release it at the market reopening."""

    def __init__(self, until: datetime):
        self.until = until
        super().__init__(until.isoformat())


def deadline(task: dict[str, Any]) -> datetime | None:
    freeze = task["inputs"].get("freeze_at")
    if freeze is None:
        return None  # Historical tasks keep their frozen execution contract.
    value = datetime.fromisoformat(freeze)
    if value.tzinfo is None:
        raise ValueError("selection freeze requires timezone")
    return value + timedelta(seconds=600)


def expired(task: dict[str, Any], now: datetime) -> bool:
    end = deadline(task)
    return end is not None and now >= end
