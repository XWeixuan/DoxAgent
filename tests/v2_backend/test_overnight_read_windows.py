from datetime import datetime

import pytest

from doxagent.api_v2.overview import measures
from doxagent.api_v2.views import Views
from doxagent.v2_read.calendar import PageCalendar
from doxagent.v2_read.repository import ReadStore


@pytest.mark.parametrize("at,day", [
    ("2026-12-17T00:59:59+00:00", "2026-12-16"),  # ET19:59:59
    ("2026-12-17T01:00:00+00:00", "2026-12-16"),  # market date advances at ET20
    ("2026-12-17T02:41:38+00:00", "2026-12-16"),  # production incident
    ("2026-12-17T06:59:59+00:00", "2026-12-16"),
    ("2026-12-17T07:00:00+00:00", "2026-12-17"),  # ET02 bucket advances
    ("2026-07-15T23:59:59+00:00", "2026-07-15"),  # daylight saving time
    ("2026-07-16T00:00:00+00:00", "2026-07-15"),
    ("2026-07-16T05:59:59+00:00", "2026-07-15"),
    ("2026-07-16T06:00:00+00:00", "2026-07-16"),
])
def test_active_weeknight_reads_follow_et02_buckets(at, day):
    now = datetime.fromisoformat(at)
    calendar = PageCalendar()
    period = calendar.period("CURRENT_TRADING_DAY", now)
    assert period["current"]["trading_days"] == [day]
    assert datetime.fromisoformat(period["current"]["start_at"]) <= now
    for selected in ("CURRENT_TRADING_DAY", "PREVIOUS_TRADING_DAY", "TRADING_DAYS_7", "TRADING_DAYS_30"):
        period = calendar.period(selected, now)
        assert set(period["current"]["trading_days"]).isdisjoint(period["previous"]["trading_days"])
        # Compare bucket membership independently of observed_until and coverage.
        daytime = calendar.period(selected, datetime.fromisoformat(day + "T18:00:00+00:00"))
        for window in ("current", "previous"):
            assert period[window]["trading_days"] == daytime[window]["trading_days"]


@pytest.mark.parametrize("at,last", [
    ("2026-12-19T01:00:00+00:00", "2026-12-18"),  # Friday close
    ("2026-12-19T17:00:00+00:00", "2026-12-18"),  # Saturday
    ("2026-12-20T22:59:59+00:00", "2026-12-18"),  # before Sunday reopen
    ("2026-09-07T17:00:00+00:00", "2026-09-04"),  # Monday holiday
])
def test_closed_periods_keep_previous_exchange_session(at, last):
    calendar = PageCalendar()
    now = datetime.fromisoformat(at)
    with pytest.raises(ValueError, match="NON_TRADING_DAY"):
        calendar.period("CURRENT_TRADING_DAY", now)
    assert calendar.period("PREVIOUS_TRADING_DAY", now)["current"]["trading_days"] == [last]


def test_overview_cost_and_derived_runtime_read_existing_bucket_without_reprojection(tmp_path):
    store = ReadStore(tmp_path / "read.db")
    store.migrate()
    seq = store.ingest("fixture", "seed", [
        dict(kind="ticker", ticker="MU", id="MU", data=dict(removed=False)),
    ], contributions=[
        dict(metric="messages", ticker="MU", entity=day, day=day, value=value)
        for day, value in [("2026-12-15", "3"), ("2026-12-16", "7"), ("2026-12-17", "99")]
    ])
    views = Views(store, PageCalendar())
    now = datetime.fromisoformat("2026-12-17T02:41:38+00:00")
    for page in ("OVERVIEW", "COST"):
        wire = views.create("owner", page, None, "CURRENT_TRADING_DAY", now=now)
        view = store.token(wire["view_id"], "owner", view=True, now=now)
        metric = measures(store, view, ["MU"], ["messages"])["messages"]
        assert metric["current"]["value"] == "7"
        assert metric["previous"]["value"] is None  # historical coverage remains unproven
        assert view["wire"]["clock"]["market_trade_date"] == "2026-12-17"
        assert view["wire"]["clock"]["semantic_day"] == "2026-12-16"
        assert view["wire"]["clock"]["session"]["value"] == "OVERNIGHT"
        runtime = views.derive(view, "RUNTIME", "MU")
        assert runtime["seq"] == view["seq"] == seq
        assert runtime["wire"]["period"]["current"]["trading_days"] == wire["period"]["current"]["trading_days"]
    with store.connect() as db:
        assert store.highwater(db) == seq
