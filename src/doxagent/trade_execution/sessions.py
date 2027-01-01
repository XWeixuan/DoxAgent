"""Calendar and venue hours are separate from the Runtime semantic day."""

import sqlite3
from functools import wraps
from copy import copy
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from doxagent.market_clock import MarketClock
from doxagent.persistent_runtime_v2.calendar import CalendarLoadRequired, MarketCalendar

from .capital import put
from .recovery import storage_busy

ET = ZoneInfo("America/New_York")


def parse_hours(text: str, zone: str) -> list[tuple[datetime, datetime]]:
    aliases = {"EST": "America/New_York", "US/Eastern": "America/New_York"}
    tz = ZoneInfo(aliases.get(zone, zone))
    spans = []
    for entry in text.split(";"):
        if not entry or "CLOSED" in entry:
            continue
        day, intervals = entry.split(":", 1)
        for interval in intervals.split(","):
            start, end = interval.split("-")
            start = f"{day}:{start}" if ":" not in start else start
            end = f"{day}:{end}" if ":" not in end else end
            a = datetime.strptime(start, "%Y%m%d:%H%M").replace(tzinfo=tz)
            b = datetime.strptime(end, "%Y%m%d:%H%M").replace(tzinfo=tz)
            if b <= a:
                b += timedelta(days=1)
            spans.append((a.astimezone(UTC), b.astimezone(UTC)))
    return spans


class _CalendarJournal:
    """Only derived session facts may skip persistence on writer contention."""

    def __init__(self, journal):
        self.journal = journal

    def __getattr__(self, name):
        return getattr(self.journal, name)

    def set(self, namespace, key, value):
        if namespace not in {"calendar", "calendar_bounds"}:
            return self.journal.set(namespace, key, value)
        # A single venue calculation can touch the same cold day repeatedly.
        # Do not multiply a per-write busy timeout across these optional facts.
        try:
            with self.journal.transaction(timeout=0, operation="value." + namespace) as db:
                put(db, namespace, key, value)
        except sqlite3.OperationalError as exc:
            if not storage_busy(exc):
                raise


def _defer_calendar(day):
    raise CalendarLoadRequired(day)


def calendar_read(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        if getattr(self, "_calendar_view", False):
            return method(self, *args, **kwargs)
        try:
            with self.calendar.journal.transaction(write=False) as db:
                local = copy(self)
                local.calendar = self.calendar.for_transaction(db)
                if self.calendar._calendar is None:
                    local.calendar._load_calendar = _defer_calendar
                local.market = MarketClock(local.calendar)
                local._calendar_view = True
                result = method(local, *args, **kwargs)
        except CalendarLoadRequired as cold:
            if getattr(self, "_cached_only", False):
                raise
            # Release the WAL snapshot before importing/building the calendar.
            self.calendar._load_calendar(cold.args[0])
            return call(self, *args, **kwargs)
        for (namespace, key), value in local.calendar._derived.items():
            self.calendar.journal.set(namespace, key, value)
        return result
    return call


class Sessions:
    def __init__(self, journal: Any, *, frozen_calendar: bool = False) -> None:
        self._calendar_view = frozen_calendar
        self.calendar = MarketCalendar(journal if frozen_calendar else _CalendarJournal(journal))
        self.market = MarketClock(self.calendar)

    def day_available(self, now):
        """Can a trade use existing facts while the background task is busy?"""
        local = copy(self)
        local._cached_only = True
        try:
            local.market_venue(now)
            local.signal_cycle(now)
            return True
        except CalendarLoadRequired:
            return False

    @calendar_read
    def bounds(self, day: date) -> tuple[datetime, datetime] | None:
        return self.calendar.session_bounds(day)

    @calendar_read
    def classify(self, now: datetime, contract: dict[str, Any]) -> str:
        venue = self.market.venue(now)
        if venue == 'CLOSED':
            return 'CLOSED'
        if contract['exchange'] == 'EARLY' and venue != 'EARLY':
            return 'CLOSED'
        if (contract['exchange'] == 'SMART' and venue == 'EARLY'
                and not contract.get('include_early')):
            return 'CLOSED'
        local = now.astimezone(ET)
        bounds = self.bounds(local.date())
        spans = parse_hours(
            contract.get("trading_hours", ""), contract.get("time_zone", "US/Eastern")
        )
        if any(a <= now < b for a, b in spans):
            if contract["exchange"] == "EARLY":
                return "EARLY"
            if contract["exchange"] == "OVERNIGHT":
                return "OVERNIGHT"
            return "RTH" if bounds and bounds[0] <= now < bounds[1] else "EXTENDED"
        return "CLOSED"

    @calendar_read
    def market_venue(self, now):
        return self.market.venue(now)

    @calendar_read
    def trading_date(self, now):
        return self.market.trading_date(now)

    @calendar_read
    def venue(self, now: Any) -> Any:
        venue = self.market.venue(now)
        return "SMART" if venue == "CLOSED" else venue

    @calendar_read
    def exit_at(self, fill_at: datetime, offset: int = 30) -> datetime:
        day = fill_at.astimezone(ET).date()
        bounds = self.bounds(day)
        if bounds and fill_at < bounds[1] - timedelta(minutes=offset):
            return bounds[1] - timedelta(minutes=offset)
        bounds = self.bounds(self.calendar.next_session(day))
        assert bounds is not None
        return bounds[1] - timedelta(minutes=offset)

    @calendar_read
    def cycle_id(self, now: datetime, offset: int = 30) -> str:
        day = now.astimezone(ET).date()
        bounds = self.bounds(day)
        if bounds and now < bounds[1] - timedelta(minutes=offset):
            return day.isoformat()
        return self.calendar.next_session(day).isoformat()

    @calendar_read
    def signal_cycle(self, at: datetime, offset: int = 30) -> dict:
        """Freeze release-time membership, independently of later ENTRY fills."""
        return dict(id=self.cycle_id(at, offset), exit_at=self.exit_at(at, offset).isoformat())
