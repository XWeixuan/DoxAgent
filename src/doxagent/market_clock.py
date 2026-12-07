"""US equity sessions and maintenance periods, independent of ET02 statistics."""
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from doxagent.semantic_clock import EASTERN, boundary


class Calendar(Protocol):
    def is_session(self, day: date) -> bool: ...


@dataclass(frozen=True)
class ClosedCycle:
    start: datetime
    reopen: datetime

    @property
    def identity(self) -> str:
        return 'closed:' + self.start.isoformat()

    @property
    def continuous_at(self) -> datetime:
        return self.reopen - timedelta(hours=2)

    @property
    def selection_at(self) -> datetime:
        return self.reopen - timedelta(minutes=5)

    @property
    def selection_deadline(self) -> datetime:
        return self.selection_at + timedelta(seconds=600)

    def release_at(self, now: datetime) -> datetime:
        if now < self.start:
            raise ValueError('time precedes closed cycle')
        if now >= self.continuous_at:
            return now
        steps = (now - self.start) // timedelta(hours=6)
        return self.start + steps * timedelta(hours=6)


class MarketClock:
    def __init__(self, calendar: Calendar):
        self.calendar = calendar

    def window(self, day: date) -> tuple[datetime, datetime] | None:
        if not self.calendar.is_session(day):
            return None
        previous = day - timedelta(days=1)
        start = boundary(previous, hour=20 if self.calendar.is_session(previous) else 18)
        extended = getattr(self.calendar, 'extended_close', None)
        close = extended(day) if extended else boundary(day, hour=20)
        # Overrides are the authority for exceptional extended-session closures;
        # an early RTH close alone does not close every executable venue.
        journal = getattr(self.calendar, 'journal', None)
        if callable(getattr(self.calendar, 'override', None)):
            override = self.calendar.override(day)
            if override.get('extended_close_at'):
                close = datetime.fromisoformat(override['extended_close_at']).astimezone(UTC)
        elif journal:
            key = f'{getattr(self.calendar, "name", "XNYS")}:{day}'
            override = journal.get('calendar_overrides', key, {})
            if override.get('extended_close_at'):
                close = datetime.fromisoformat(override['extended_close_at']).astimezone(UTC)
        return start, close

    def trading_date(self, at: datetime) -> date:
        self._aware(at)
        day = at.astimezone(EASTERN).date()
        for offset in range(367):
            candidate = day + timedelta(days=offset)
            bounds = self.window(candidate)
            if bounds and at < bounds[1]:
                return candidate
        raise ValueError('no market session within one year')

    def closed_cycle(self, at: datetime) -> ClosedCycle | None:
        day = self.trading_date(at)
        bounds = self.window(day)
        assert bounds is not None
        if at >= bounds[0]:
            return None
        for offset in range(1, 367):
            previous = self.window(day - timedelta(days=offset))
            if previous:
                return ClosedCycle(previous[1], bounds[0])
        raise ValueError('no preceding market session within one year')

    def venue(self, at: datetime) -> str:
        day = self.trading_date(at)
        bounds = self.window(day)
        assert bounds is not None
        if not bounds[0] <= at < bounds[1]:
            return 'CLOSED'
        return 'EARLY' if at < boundary(day - timedelta(days=1), hour=21) else 'SMART'

    def expires_at(self, day: date) -> datetime:
        bounds = self.window(day)
        if bounds is None:
            raise ValueError('not a trading date')
        return bounds[1]

    def maintenance_period(self, at: datetime) -> tuple[datetime, datetime]:
        self._aware(at)
        day = at.astimezone(EASTERN).date()
        points = set()
        for offset in range(-10, 11):
            current = day + timedelta(days=offset)
            bounds = self.window(current)
            if bounds is None:
                continue
            points.add(boundary(current))
            # Long closure boundaries are maintenance boundaries; daily EARLY
            # handoffs are not. No maintenance is generated inside a closure.
            next_day = current + timedelta(days=1)
            if not self.calendar.is_session(next_day):
                points.add(bounds[1])
            if not self.calendar.is_session(current - timedelta(days=1)):
                points.add(bounds[0])
        before = [p for p in points if p <= at]
        after = [p for p in points if p > at]
        if not before or not after:
            raise ValueError('maintenance period outside calendar horizon')
        return max(before), min(after)

    @staticmethod
    def _aware(at: datetime) -> None:
        if at.tzinfo is None:
            raise ValueError('timezone-aware timestamp required')
