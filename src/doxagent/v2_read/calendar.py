"""Pure page calendar using the same exchange sessions and ET02 boundaries as Runtime."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from doxagent.api_v2.dto import available, coverage, missing
from doxagent.persistent_runtime_v2.calendar import MarketCalendar
from doxagent.semantic_clock import boundary, semantic_day

from .repository import instant


class CalendarCache:
    def __init__(self, values: dict[tuple[str, str], Any] | None = None) -> None:
        self.values = values or {}

    def get(self, namespace: str, key: str, default: Any = None) -> Any:
        return self.values.get((namespace, key), default)

    def set(self, namespace: str, key: str, value: Any) -> None:
        self.values[(namespace, key)] = value


class PageCalendar:
    def __init__(self, cache: CalendarCache | None = None) -> None:
        self.calendar = MarketCalendar(cache or CalendarCache())  # type: ignore[arg-type]

    def previous(self, before: date, count: int = 1) -> list[date]:
        days = []
        for offset in range(1, count * 4 + 367):
            day = before - timedelta(days=offset)
            if self.calendar.is_session(day):
                days.append(day)
            if len(days) == count:
                return list(reversed(days))
        raise ValueError("CALENDAR_UNAVAILABLE")

    def display_day(self, day: date) -> date:
        """Sunday's ET02 bucket is part of Monday's read window, not a new trade day.

        Keep the stored semantic day (and Runtime business clock) unchanged.
        A Monday exchange holiday has no Sunday-night Monday session to join.
        """
        monday = day + timedelta(days=1)
        return monday if day.weekday() == 6 and self.calendar.is_session(monday) else day

    def previous_semantic(self, before: date, count: int) -> list[date]:
        days = []
        day = before
        while len(days) < count:
            day -= timedelta(days=1)
            if self.display_day(day) == day:
                days.append(day)
        return list(reversed(days))

    def clock(self, now: datetime, *, maintenance_pending: bool | None = None) -> dict[str, Any]:
        day = semantic_day(now)
        from doxagent.market_clock import MarketClock
        market = MarketClock(self.calendar)
        trade_day = market.trading_date(now)
        bounds = self.calendar.session_bounds(trade_day)
        cycle = market.closed_cycle(now)
        venue = market.venue(now)
        if cycle:
            session = 'CLOSED_ACCUMULATING' if now < cycle.continuous_at else 'CLOSED_MONITORING'
            start, end = cycle.start, cycle.reopen
        elif venue == 'EARLY':
            session = 'EARLY'
            start = market.window(trade_day)[0]
            end = boundary(trade_day - timedelta(days=1), hour=21)
        else:
            open_at, close_at = bounds
            if now < boundary(trade_day, hour=4):
                session, start, end = 'OVERNIGHT', boundary(trade_day - timedelta(days=1), hour=21), boundary(trade_day, hour=4)
            elif now < open_at:
                session, start, end = 'PRE_MARKET', boundary(trade_day, hour=4), open_at
            elif now < close_at:
                session, start, end = 'REGULAR', open_at, close_at
            else:
                session, start, end = 'POST_MARKET', close_at, market.window(trade_day)[1]
        maintain_start, maintain_end = market.maintenance_period(now)
        return {
            "semantic_day": str(day),
            "timezone": "America/New_York",
            "boundary_local_time": "02:00:00",
            "is_trading_day": available(cycle is None),
            "market_trade_date": str(trade_day),
            "closed_cycle_id": cycle.identity if cycle else None,
            "runtime_release_at": instant(min(cycle.release_at(now) + timedelta(hours=6), cycle.continuous_at)) if cycle and now < cycle.continuous_at else None,
            "selection_at": instant(cycle.selection_at) if cycle else None,
            "maintenance_start_at": instant(maintain_start),
            "maintenance_end_at": instant(maintain_end),
            "previous_trading_day": available(str(self.previous(trade_day)[0])),
            "calendar_version": self.calendar.calendar_version,
            "session": available(session) if session else missing(),
            "session_start_at": available(instant(start)) if start else missing(),
            "session_end_at": available(instant(end)) if end else missing(),
            "next_minute_at": instant(now.replace(second=0, microsecond=0) + timedelta(minutes=1)),
        }

    def window(self, days: list[date], now: datetime, *, semantic: bool = False) -> dict[str, Any]:
        # Consumers select stored ET02 bucket keys. Include Sunday's original key
        # once, without rewriting facts or replaying any message/Runtime work.
        buckets = sorted(set(days) | {
            day - timedelta(days=1) for day in days
            if day.weekday() == 0 and self.calendar.is_session(day)
        })
        start, end = boundary(buckets[0]), boundary(buckets[-1] + timedelta(days=1))
        return {
            "start_at": instant(start),
            "end_at": instant(end),
            "observed_until": instant(min(now, end)),
            "trading_days": [str(d) for d in buckets],
            # Count selected display days; a Sunday alias is not another day.
            "trading_day_count": len(days),
            "membership": "LISTED_SEMANTIC_DAYS" if semantic or buckets != days else "LISTED_TRADING_DAYS",
            "coverage": coverage(
                complete=now >= end,
                at=instant(min(now, end)),
                reasons=[] if now >= end else ["WINDOW_INCOMPLETE"],
            ),
        }

    def period(
        self, selected: str, now: datetime, *, first_at: datetime | None = None, semantic: bool = False
    ) -> dict[str, Any]:
        day = semantic_day(now)
        if not semantic:
            from doxagent.market_clock import MarketClock
            market = MarketClock(self.calendar)
            day = market.trading_date(now)
        if selected == "ALL":
            first = first_at or now
            start_day = semantic_day(first)
            count = sum(
                self.calendar.is_session(start_day + timedelta(days=i))
                for i in range((day - start_day).days + 1)
            )
            return {
                "selected": selected,
                "current": {
                    "start_at": instant(first),
                    "end_at": instant(now),
                    "observed_until": instant(now),
                    "trading_days": [],
                    "trading_day_count": count,
                    "membership": "ALL_SEMANTIC_DAYS",
                    "coverage": coverage(at=instant(now)),
                },
                "previous": None,
                "comparison_applicable": False,
                "comparison_reasons": ["NO_PREVIOUS_WINDOW"],
            }
        # The market date advances at the evening open; projected facts keep
        # their ET02 bucket. Do not select tomorrow's empty statistics overnight.
        # Closed periods still use the next market date to find the last session.
        if not semantic and now < boundary(day) and market.closed_cycle(now) is None:
            day = self.display_day(semantic_day(now))
        if semantic:
            day = self.display_day(day)
        if selected == "PREVIOUS_TRADING_DAY":
            current = self.previous(day)
        elif selected == "CURRENT_TRADING_DAY":
            if not semantic and (market.closed_cycle(now) is not None or not self.calendar.is_session(day)):
                raise ValueError("NON_TRADING_DAY")
            current = [day]
        elif selected in {"TRADING_DAYS_7", "TRADING_DAYS_30"}:
            count = int(selected.rsplit("_", 1)[1])
            current = (self.previous_semantic(day + timedelta(days=1), count) if semantic
                       else self.previous(day + timedelta(days=1), count))
        else:
            raise ValueError("INVALID_PERIOD")
        previous = (self.previous_semantic(current[0], len(current))
                    if semantic and selected != "PREVIOUS_TRADING_DAY" else self.previous(current[0], len(current)))
        complete = now >= boundary(current[-1] + timedelta(days=1))
        return {
            "selected": selected,
            "current": self.window(current, now, semantic=semantic),
            "previous": self.window(previous, now, semantic=semantic),
            "comparison_applicable": complete,
            "comparison_reasons": [] if complete else ["WINDOW_INCOMPLETE"],
        }
