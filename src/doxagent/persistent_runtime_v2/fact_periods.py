"""Fact membership is assigned at durable insertion, not by source/Case date."""

from functools import lru_cache
from types import SimpleNamespace

from doxagent.market_clock import MarketClock


def visible_pending(repository, journal, ticker, at):
    """Current period plus its one boundary handoff; older backlog is O2-only.

    Match the original non-rolling Provisional lifetime using maintenance
    boundaries, rather than granting every historical PENDING fact a new life.
    """
    from datetime import timedelta
    from .calendar import MarketCalendar

    market = MarketClock(MarketCalendar(journal).snapshot())
    start, _ = market.maintenance_period(at)
    previous, _ = market.maintenance_period(start - timedelta(microseconds=1))
    return repository.pending_provisional(ticker, visible_since=previous, visible_at=at)


@lru_cache(maxsize=3)
def warm(year):
    import exchange_calendars

    return exchange_calendars.get_calendar(
        "XNYS", start=f"{year - 1}-01-01", end=f"{year + 1}-12-31"
    )


def period(db, at):
    def get(namespace, key, default=None):
        import json

        row = db.execute(
            "SELECT payload FROM runtime_values WHERE namespace=? AND key=?", (namespace, key)
        ).fetchone()
        return json.loads(row[0]) if row else default

    class Calendar:
        name = "XNYS"
        journal = SimpleNamespace(get=get)

        def is_session(self, day):
            override = get("calendar_overrides", f"XNYS:{day}")
            if override is not None:
                return bool(override["is_session"])
            return bool(warm(at.year).is_session(day.isoformat()))

        def extended_close(self, day):
            from doxagent.semantic_clock import EASTERN, boundary

            override = get("calendar_overrides", f"XNYS:{day}", {})
            if override.get("close_at"):
                from datetime import datetime

                close = datetime.fromisoformat(override["close_at"])
            else:
                close = warm(at.year).session_close(day.isoformat()).to_pydatetime()
            return boundary(day, hour=17 if close.astimezone(EASTERN).hour < 16 else 20)

    return MarketClock(Calendar()).maintenance_period(at)
