from datetime import UTC, date, datetime

import pytest

from doxagent.api_v2.overview import measures
from doxagent.api_v2.views import Views
from doxagent.semantic_clock import semantic_day
from doxagent.v2_read.calendar import PageCalendar
from doxagent.v2_read.repository import ReadStore


@pytest.mark.parametrize("at", [
    "2026-12-06T23:00:00+00:00",  # Sunday EARLY
    "2026-12-07T02:00:00+00:00",  # Sunday SMART
    "2026-12-07T06:59:59+00:00",  # before the Monday ET02 boundary
    "2026-12-07T07:00:00+00:00",
    "2026-12-07T10:00:00+00:00",
])
@pytest.mark.parametrize("semantic", [False, True])
def test_sunday_and_monday_remain_one_read_window(at, semantic):
    now = datetime.fromisoformat(at)
    period = PageCalendar().period("CURRENT_TRADING_DAY", now, semantic=semantic)
    window = period["current"]
    assert window["trading_days"] == ["2026-12-06", "2026-12-07"]
    assert window["trading_day_count"] == 1
    assert window["start_at"] == "2026-12-06T07:00:00Z"
    assert not set(window["trading_days"]) & set(period["previous"]["trading_days"])
    assert PageCalendar().period("PREVIOUS_TRADING_DAY", now, semantic=semantic)["current"]["trading_days"] == ["2026-12-04"]
    # Display grouping must never change Runtime's underlying ET02 business day.
    expected = date(2026, 12, 7) if now.day == 7 and now.hour >= 7 else date(2026, 12, 6)
    assert semantic_day(now) == expected


@pytest.mark.parametrize("semantic", [False, True])
@pytest.mark.parametrize("selected", ["TRADING_DAYS_7", "TRADING_DAYS_30"])
@pytest.mark.parametrize("at", ["2026-12-07T10:00:00+00:00", "2026-12-08T10:00:00+00:00", "2026-12-09T10:00:00+00:00"])
def test_multi_day_windows_have_unique_disjoint_bucket_membership(semantic, selected, at):
    period = PageCalendar().period(selected, datetime.fromisoformat(at), semantic=semantic)
    current, previous = period["current"], period["previous"]
    count = int(selected.split("_")[-1])
    assert current["trading_day_count"] == previous["trading_day_count"] == count
    assert "2026-12-06" in current["trading_days"]
    assert len(current["trading_days"]) == len(set(current["trading_days"]))
    assert not set(current["trading_days"]) & set(previous["trading_days"])


def test_holiday_monday_is_not_an_invented_market_session_and_saturday_stays_visible():
    calendar = PageCalendar()
    assert calendar.display_day(date(2026, 9, 6)) == date(2026, 9, 6)  # Labor Day Monday
    saturday = calendar.period("CURRENT_TRADING_DAY", datetime(2026, 12, 5, 17, tzinfo=UTC), semantic=True)
    assert saturday["current"]["trading_days"] == ["2026-12-05"]


def test_all_keeps_its_original_raw_range_and_does_not_count_future_monday():
    now = datetime(2026, 12, 6, 23, tzinfo=UTC)
    first = datetime(2026, 12, 4, 12, tzinfo=UTC)
    window = PageCalendar().period("ALL", now, first_at=first, semantic=True)["current"]
    assert window["start_at"] == "2026-12-04T12:00:00Z"
    assert window["end_at"] == "2026-12-06T23:00:00Z"
    assert window["trading_days"] == []
    assert window["trading_day_count"] == 1


def test_real_view_metrics_and_message_filter_share_sunday_alias_without_reprojection(tmp_path):
    store = ReadStore(tmp_path / "read.db")
    store.migrate()
    days = ["2026-12-04", "2026-12-05", "2026-12-06", "2026-12-07"]
    records = [dict(kind="ticker", ticker="MU", id="MU", data=dict(removed=False))]
    records += [dict(kind="message", ticker="MU", id=day, day=day, sort=day, data=dict(title=day)) for day in days]
    seq = store.ingest("fixture", "seed", records, contributions=[
        dict(metric="messages", ticker="MU", entity=day, day=day, value="1") for day in days
    ])
    views = Views(store, PageCalendar())
    now = datetime(2026, 12, 7, 10, tzinfo=UTC)
    for page, ticker in [("OVERVIEW", None), ("MESSAGE_BUS", "MU"), ("RUNTIME", "MU")]:
        wire = views.create("owner", page, ticker, "CURRENT_TRADING_DAY", now=now)
        view = store.token(wire["view_id"], "owner", view=True, now=now)
        assert measures(store, view, ["MU"], ["messages"])["messages"]["current"]["value"] == "2"
        items = store.page("message", "MU", view["seq"], days=wire["period"]["current"]["trading_days"], limit=20)
        assert {item["id"] for item in items} == {"2026-12-06", "2026-12-07"}
    with store.connect() as db:
        assert store.highwater(db) == seq
        assert db.execute("SELECT day FROM object_current WHERE kind='message' AND id='2026-12-06'").fetchone()[0] == "2026-12-06"
