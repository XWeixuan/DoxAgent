from contextlib import contextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace

from doxagent.market_clock import MarketClock
from doxagent.persistent_runtime_v2.calendar import MarketCalendar
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.persistent_runtime_v2.schedule235 import filter_stream
from doxagent.v2_control.repository import ControlRepository


def test_warm_clock_uses_one_fresh_calendar_snapshot_and_observes_override(tmp_path, monkeypatch):
    journal = RuntimeJournal(tmp_path / 'runtime.db')
    calendar = MarketCalendar(journal)
    at = datetime(2026, 12, 6, 23, tzinfo=UTC)
    expected = MarketClock(calendar).maintenance_period(at)
    original, reads = journal.transaction, []

    @contextmanager
    def counted(**kwargs):
        reads.append(kwargs)
        with original(**kwargs) as db:
            yield db

    monkeypatch.setattr(journal, 'transaction', counted)
    view = calendar.snapshot()
    assert MarketClock(view).maintenance_period(at) == expected
    assert len(reads) == 1 and not reads[0]['write']
    # Each calculation gets a fresh view; there is no TTL on calendar changes.
    journal.set('calendar_overrides', 'XNYS:2026-12-07', {'is_session': False})
    assert view.is_session(date(2026, 12, 7))
    assert not calendar.snapshot().is_session(date(2026, 12, 7))
    journal.delete('calendar_overrides', 'XNYS:2026-12-07')
    assert calendar.snapshot().is_session(date(2026, 12, 7))


def test_control_reader_reuses_connection_without_holding_stale_snapshot(tmp_path):
    journal = RuntimeJournal(tmp_path / 'runtime.db')
    control = ControlRepository(journal)
    journal.set('test', 'value', 1)
    with control.read() as first:
        assert first.execute("SELECT payload FROM runtime_values WHERE namespace='test'").fetchone()[0] == '1'
    # A different writer commits between reads on the same reader connection.
    RuntimeJournal(journal.path, initialize=False).set('test', 'value', 2)
    with control.read() as second:
        assert first is second
        assert second.execute("SELECT payload FROM runtime_values WHERE namespace='test'").fetchone()[0] == '2'
    assert not second.in_transaction


def test_empty_stream_still_freezes_the_closed_slot_highwater(tmp_path):
    from tests.test_market_clock_235 import at, clock

    journal = RuntimeJournal(tmp_path / 'runtime.db')
    owner = SimpleNamespace(journal=journal, calendar=clock().calendar, uses_235=lambda _: True)
    assert filter_stream(owner, 'MU', [], at('2026-12-05T02:00'), head=10) == []
    late = SimpleNamespace(item=SimpleNamespace(stream_offset=11, published_at=at('2026-12-05T01:59')))
    assert filter_stream(owner, 'MU', [late], at('2026-12-05T02:01'), head=11) == []
    assert journal.get('release235', 'MU')['head'] == 10
