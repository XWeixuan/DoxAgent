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


def test_pending_fact_decode_reuse_keeps_fresh_membership_and_payload(tmp_path, monkeypatch):
    from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate

    journal = RuntimeJournal(tmp_path / 'runtime.db')
    repository = SQLitePersistentRuntimeV2Repository(journal.path)

    def add(identity):
        return repository.allocate_provisional(
            ticker='MU', trading_date=date(2026, 12, 4), case_id='original',
            source_message_id=identity, candidate_index=0,
            candidate=RuntimeFactCandidate(proposition=identity, assertion_state='ACTUAL'),
            published_max_event_numeric_id=1)

    first = add('one')
    assert [v.candidate.proposition for v in repository.pending_provisional('MU')] == ['one']
    from unittest.mock import Mock
    decode = Mock(wraps=repository.content.text)
    monkeypatch.setattr(repository.content, 'text', decode)
    assert repository.pending_provisional('MU')[0] == first
    decode.assert_not_called()
    add('two')
    assert {v.candidate.proposition for v in repository.pending_provisional('MU')} == {'one', 'two'}
    with repository._connect() as db:
        db.execute("UPDATE runtime_v2_candidates SET payload_json=json_set(payload_json,'$.candidate.proposition','updated') WHERE source_message_id='one'")
    assert {v.candidate.proposition for v in repository.pending_provisional('MU')} == {'updated', 'two'}
    with repository._connect() as db:
        db.execute("UPDATE runtime_v2_candidates SET daily_status='PROCESSED' WHERE source_message_id='one'")
        db.execute("INSERT INTO runtime_v2_admission_exclusions VALUES('two','{}')")
    assert repository.pending_provisional('MU') == []
    assert not repository._pending_fact_cache['MU']


def test_light_admission_reads_pending_facts_once_at_w1_boundary(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source

    service, _, _ = light_runtime(tmp_path)
    try:
        read = Mock(wraps=service.repository.pending_provisional)
        monkeypatch.setattr(service.repository, 'pending_provisional', read)
        service.execute_message(_source())
        assert read.call_count == 1
    finally:
        service.close()


def test_startup_recovery_joins_gaps_by_task_without_history_scan(tmp_path):
    journal = RuntimeJournal(tmp_path / 'runtime.db')
    with journal.transaction(write=False, expand=False) as db:
        plan = db.execute(
            "EXPLAIN QUERY PLAN SELECT t.id FROM runtime_tasks t JOIN runtime_gaps g ON g.task_id=t.id "
            "WHERE t.ticker='MU' AND t.kind='CASE' AND t.status='FAILED' AND g.code='RuntimeError'"
        ).fetchall()
    assert any('SEARCH g USING INDEX runtime_gaps_task' in row[3] for row in plan)


def test_expired_pending_facts_are_o2_only_and_are_not_decoded_for_models(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.fact_periods import visible_pending
    from tests.test_market_clock_235 import at
    import doxagent.persistent_runtime_v2.repository as module

    clock = [at('2026-12-03T12:00').astimezone(UTC)]
    journal = RuntimeJournal(tmp_path / 'runtime.db', clock=lambda: clock[0])
    repository = SQLitePersistentRuntimeV2Repository(journal.path)
    monkeypatch.setattr(module, 'utc_now', journal.clock)

    def add(identity, when):
        clock[0] = at(when).astimezone(UTC)
        repository.allocate_provisional(
            ticker='MU', trading_date=date(2026, 12, 3), case_id='original',
            source_message_id=identity, candidate_index=0,
            candidate=RuntimeFactCandidate(proposition=identity, assertion_state='ACTUAL'),
            published_max_event_numeric_id=1)

    add('expired', '2026-12-03T12:00')
    add('friday', '2026-12-04T19:00')
    add('weekend', '2026-12-05T12:00')
    add('reopen', '2026-12-06T18:01')
    # New insertion is allowed into its true new period, despite old Case date.
    decode = Mock(wraps=repository.content.text)
    monkeypatch.setattr(repository.content, 'text', decode)
    selected = visible_pending(repository, journal, 'MU', at('2026-12-06T18:02').astimezone(UTC))
    assert {v.candidate.proposition for v in selected} == {'weekend', 'reopen'}
    assert decode.call_count == 2  # SQL excludes expired backlog before expansion.
    assert len(repository.pending_provisional('MU')) == 4  # Maintain retains it all.
    # Legacy D+2 backlog cannot become current just because it arrived late.
    with repository._connect() as db:
        db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id=NULL WHERE source_message_id='reopen'")
    assert {v.candidate.proposition for v in visible_pending(
        repository, journal, 'MU', at('2026-12-06T18:02').astimezone(UTC))} == {'weekend'}


def test_weekend_and_daily_handoffs_do_not_roll_old_fact_visibility(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from doxagent.persistent_runtime_v2.fact_periods import visible_pending
    from tests.test_market_clock_235 import at

    journal = RuntimeJournal(tmp_path / 'runtime.db')
    repository = SimpleNamespace(pending_provisional=Mock(return_value=[]))
    for moment, lower in [('2026-12-06T17:55', '2026-12-04T02:00'),
                          ('2026-12-06T18:00', '2026-12-04T20:00'),
                          ('2026-12-07T02:00', '2026-12-06T18:00')]:
        visible_pending(repository, journal, 'MU', at(moment).astimezone(UTC))
        assert repository.pending_provisional.call_args.kwargs['visible_since'] == at(lower)


def test_w3_fallback_uses_the_w1_frozen_facts_after_a_period_switch(tmp_path, monkeypatch):
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate, W1NoveltyResult
    from doxagent.persistent_runtime_v2.w3_execution import W3Execution
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source

    service, journal, _ = light_runtime(tmp_path)
    try:
        case = service.execute_message(_source())
        fact = service.repository.allocate_provisional(
            ticker='MU', trading_date=case.trading_date, case_id=case.case_id,
            source_message_id='frozen', candidate_index=0,
            candidate=RuntimeFactCandidate(proposition='frozen evidence', assertion_state='ACTUAL'),
            published_max_event_numeric_id=9998)
        case.frozen_inputs['provisional'] = [fact.model_dump(mode='json')]
        case.w1_final = W1NoveltyResult(result='NEW', confidence='normal',
            reference_ids=[fact.provisional_event_id], reason='test')
        journal.delete('round_inputs', f'{case.case_id}:W1:R2')
        monkeypatch.setattr(service, '_visible_provisional', lambda _: (_ for _ in ()).throw(AssertionError('fresh facts would change W1 aliases')))
        execution = object.__new__(W3Execution)
        execution.service, execution.journal = service, journal
        values = execution._events(case)
        assert len(values) == 1 and values[0]['candidate']['proposition'] == 'frozen evidence'
    finally:
        service.close()


def test_recovery_reads_only_active_indexes_and_keeps_all_active_kinds(tmp_path, monkeypatch):
    import time
    from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
    from doxagent.runtime_scheduler.v2 import V2Scheduler
    from doxagent.v2_control.repository import ControlRepository

    journal = RuntimeJournal(tmp_path / 'runtime.db')
    SQLitePersistentRuntimeV2Repository(journal.path)
    ControlRepository(journal).migrate()
    # Non-CASE tasks must remain discoverable too.
    journal.put_task('o2', 'MU', 'MAINTENANCE', {})
    ticked = []
    scheduler = object.__new__(V2Scheduler)
    scheduler.runtime_v2_service = SimpleNamespace(journal=journal, coordinator=SimpleNamespace(
        tick_existing=ticked.append, tick=lambda ticker: None))
    scheduler._health_next = time.monotonic() + 100
    queries, original = [], journal.transaction

    @contextmanager
    def traced(**kwargs):
        with original(**kwargs) as db:
            if kwargs.get('operation') == 'recovery.tickers':
                db.set_trace_callback(queries.append)
            yield db
            db.set_trace_callback(None)

    monkeypatch.setattr(journal, 'transaction', traced)
    scheduler._recover_existing_once()
    sql = next(q for q in queries if q.startswith('SELECT DISTINCT ticker'))
    with original(write=False, expand=False) as db:
        plan = '\n'.join(r[3] for r in db.execute('EXPLAIN QUERY PLAN ' + sql))
        assert [r[0] for r in db.execute(sql)] == ['MU']
    assert 'runtime_tasks_recovery_active' in plan
    assert 'idx_runtime_v2_effects_pending' in plan
    assert 'idx_runtime_v2_effects_running' in plan
    assert 'idx_runtime_v2_effects_case_state' not in plan
