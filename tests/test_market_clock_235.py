from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from doxagent.market_clock import MarketClock
from doxagent.persistent_runtime_v2.selection_clock import deadline, expired
from doxagent.trade_execution.order_session import apply_order_session

ET = ZoneInfo('America/New_York')


def at(value):
    return datetime.fromisoformat(value).replace(tzinfo=ET)


def clock(holidays=()):
    return MarketClock(SimpleNamespace(is_session=lambda d: d.weekday() < 5 and d not in holidays))


def test_normal_weekend_and_absolute_deadline():
    c = clock()
    cycle = c.closed_cycle(at('2026-12-06T15:59'))
    assert cycle.start == at('2026-12-04T20:00')
    assert cycle.reopen == at('2026-12-06T18:00')
    assert cycle.continuous_at == at('2026-12-06T16:00')
    assert cycle.selection_at == at('2026-12-06T17:55')
    assert cycle.selection_deadline == at('2026-12-06T18:05')
    assert cycle.release_at(at('2026-12-06T15:59')) == at('2026-12-06T14:00')
    task = {'inputs': {'freeze_at': cycle.selection_at.isoformat()}}
    assert deadline(task) == cycle.selection_deadline
    assert not expired(task, at('2026-12-06T18:04:59'))
    assert expired(task, at('2026-12-06T18:05'))
    assert expired(task, at('2026-12-07T18:05'))  # restarting does not extend it


def test_holiday_reopen_and_maintenance():
    c = clock({date(2027, 1, 18)})
    cycle = c.closed_cycle(at('2027-01-17T18:00'))
    assert cycle.reopen == at('2027-01-18T18:00')
    assert c.maintenance_period(at('2027-01-17T18:00')) == (
        at('2027-01-15T20:00'), at('2027-01-18T18:00'))
    assert c.maintenance_period(at('2027-01-18T18:00'))[1] == at('2027-01-19T02:00')


def test_dst_six_hours_are_elapsed_time():
    c = clock()
    cycle = c.closed_cycle(at('2027-03-14T10:00'))
    point = cycle.release_at(at('2027-03-14T10:00'))
    assert (point - cycle.start) % timedelta(hours=6) == timedelta(0)
    assert cycle.continuous_at == at('2027-03-14T16:00')


@pytest.mark.parametrize('value,venue', [
    ('2026-12-06T17:59', 'CLOSED'), ('2026-12-06T18:00', 'EARLY'),
    ('2026-12-06T21:00', 'SMART'), ('2026-12-07T01:59', 'SMART'),
    ('2026-12-07T02:01', 'SMART'), ('2026-12-07T20:30', 'EARLY'),
    ('2026-12-07T21:00', 'SMART'), ('2026-12-11T20:00', 'CLOSED'),
])
def test_venue_boundaries(value, venue):
    c = clock()
    assert c.venue(at(value)) == venue
    if value.startswith('2026-12-07T0'):
        assert c.trading_date(at(value)) == date(2026, 12, 7)


def test_early_parameters_and_old_sdk_rejected_for_include_early():
    order = SimpleNamespace()
    apply_order_session(order, 'EARLY', {'exchange': 'EARLY'})
    assert order.tif == 'DAY' and order.outsideRth is False
    with pytest.raises(ValueError, match='IBKR_API_EARLY_UNSUPPORTED'):
        apply_order_session(order, 'EXTENDED', {'exchange': 'SMART', 'include_early': True})
    with pytest.raises(ValueError, match='ORDER_SESSION_MISMATCH'):
        apply_order_session(order, 'EXTENDED', {'exchange': 'EARLY'})


def test_light_trade_crosses_0200_without_expiry(tmp_path):
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source
    service, journal, clock_value = light_runtime(tmp_path)
    try:
        clock_value[0] = at('2026-12-07T01:59')
        case = service.execute_message(_source().model_copy(update={
            'message_bus_event_time': clock_value[0]}))
        assert case.market_trade_date == date(2026, 12, 7)
        clock_value[0] = at('2026-12-07T02:01')
        service.process_pending_effects()
        service.process_pending_effects()
        intent = journal.values('trade_intents')[0]
        assert intent['status'] == 'READY'
        assert datetime.fromisoformat(intent['expires_at']) == at('2026-12-07T20:00')
    finally:
        service.close()


def test_official_early_close_uses_late_session_1700_not_rth_1300(tmp_path):
    from doxagent.persistent_runtime_v2.calendar import MarketCalendar
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    journal = RuntimeJournal(tmp_path / 'calendar.db')
    market = MarketClock(MarketCalendar(journal))
    assert market.venue(at('2026-11-27T16:59')) == 'SMART'
    cycle = market.closed_cycle(at('2026-11-27T17:00'))
    assert cycle.start == at('2026-11-27T17:00')
    assert cycle.reopen == at('2026-11-29T18:00')
    assert market.maintenance_period(at('2026-11-27T13:00'))[1] == cycle.start
    journal.set('calendar_overrides', 'XNYS:2026-11-27', dict(is_session=True,
        extended_close_at=at('2026-11-27T18:00').isoformat()))
    assert MarketClock(MarketCalendar(journal)).window(date(2026, 11, 27))[1] == at('2026-11-27T18:00')


def test_selection_worker_uses_one_prompt_copy_and_absolute_deadline(monkeypatch):
    import asyncio
    import json

    from doxagent.persistent_runtime_v2 import selection
    writes, requests = {}, []

    class Worker:
        def __init__(self, *args, **kwargs):
            pass

        async def write_text(self, run, name, text):
            writes[name] = text

        async def aclose(self):
            pass

    class Receipt:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, request):
            requests.append(request)
            return SimpleNamespace(status='succeeded', final_response=json.dumps({
                'selection_id': 's', 'candidate_id': None, 'reason': 'none'}))

    monkeypatch.setattr(selection, 'HttpCodexWorkerClient', Worker)
    monkeypatch.setattr(selection, 'ReceiptWorker', Receipt)
    settings = SimpleNamespace(codex_worker_base_url='http://worker',
        codex_worker_bearer_token='', codex_capability_secret='', codex_model_provider=None,
        persistent_runtime_v2_w3_timeout_seconds=600)
    owner = selection.WeekendSelection(settings, None, None)
    task = dict(id='s', ticker='MU', due_at=at('2026-12-06T17:55').isoformat(),
        inputs={'freeze_at': at('2026-12-06T17:55').isoformat()},
        receipt={'skill': 'WEEKEND_SENTINEL', 'trade_prompt': 'TRADE_SENTINEL'})
    result = asyncio.run(owner._judge(task, {'candidates': []}))
    assert result.candidate_id is None
    request = requests[0]
    assert request.deadline_at == at('2026-12-06T18:05')
    assert (request.model, request.effort, request.web_search_mode) == (
        'gpt-6.2-sol', 'high', 'live')
    assert request.prompt.count('WEEKEND_SENTINEL') == request.prompt.count('TRADE_SENTINEL') == 1
    assert writes['AGENTS.md'] == ''
