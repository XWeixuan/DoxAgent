from datetime import date

import pytest

from doxagent.event_library.contracts import DeltaResolution, ResidualDeltaResolution
from doxagent.event_library.delta_compiler import DeltaCompiler
from doxagent.event_library.repository import EventLibraryRepository
from tests.test_event_library_foundation import _snapshot


def test_initialization_keep_is_read_compatibility_not_output_route():
    old = ResidualDeltaResolution(delta_id='D1', resolution='KEEP_PENDING')
    assert old.resolution is DeltaResolution.DROP_INVALID
    assert old.model_dump(mode='json')['resolution'] == 'DROP_INVALID'
    assert 'KEEP_PENDING' not in DeltaResolution.__members__


def test_retry_has_real_attempt_identity_and_terminal_is_absorbing(tmp_path):
    repo = EventLibraryRepository(tmp_path/'events.sqlite3')
    compiler = DeltaCompiler(repo)
    snapshot = _snapshot()
    first = compiler.compile(snapshot)
    initial = repo.settle_failed_attempt(first, retry=True)
    assert set(initial.values()) == {'RETRY_PENDING'}
    retry = snapshot.model_copy(update={
        'snapshot_id': snapshot.snapshot_id+'-next-period',
        'atomics': [a.model_copy(update={'attempt_no': 2}) for a in snapshot.atomics],
    })
    second = compiler.compile(retry)
    assert len(second.items) == len(first.items)
    assert all(x.attempt_no == 2 for x in second.items)
    assert [x.runtime_atomic_version for x in second.items] == [x.runtime_atomic_version for x in first.items]
    final = repo.settle_failed_attempt(second, retry=True)
    assert set(final.values()) == {'DROP_INVALID'}
    assert repo.settle_failed_attempt(first, retry=True) == final
    with repo._read() as db:
        assert db.execute("SELECT count(*) FROM delta_items WHERE status='PENDING'").fetchone()[0] == 0


def test_seen_unfinished_cannot_be_silently_nooped(tmp_path):
    repo = EventLibraryRepository(tmp_path/'events.sqlite3')
    snapshot = _snapshot()
    DeltaCompiler(repo).compile(snapshot)
    with pytest.raises(ValueError, match='ORIGINAL_ATTEMPT'):
        DeltaCompiler(repo).compile(snapshot.model_copy(update={'snapshot_id': 'different-owner'}))


def test_period_input_filters_before_payload_decode_and_restores_retry(tmp_path, monkeypatch):
    from datetime import timedelta
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from tests.test_persistent_runtime_v2 import _source
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.normal_o2 import freeze_candidates

    runtime,journal,_,control=maintenance_fixture(tmp_path)
    monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',journal.clock)
    try:
        case=runtime.execute_message(_source())
        facts=[runtime.repository.allocate_provisional(
            ticker='MU',trading_date=case.trading_date,source_message_id=case.source.source_message_id,
            candidate_index=i,candidate=RuntimeFactCandidate(proposition=f'finite fact {i}',assertion_state='ACTUAL'),
            published_max_event_numeric_id=0,case_id=case.case_id) for i in range(3)]
        period=facts[0].maintenance_period_id
        with journal.transaction(expand=False) as db:
            # The expired payload is deliberately undecodable: SQL must exclude it.
            db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id='2000',payload_json='invalid' WHERE candidate_index=1")
            db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id='2000',o2_disposition='RETRY_PENDING',o2_retry_period_id=? WHERE candidate_index=2",(period,))
        task=journal.claim('maintain')
        task['inputs'].update(period235=True,period_start=period,cutoff=(journal.clock()+timedelta(seconds=1)).isoformat())
        values=freeze_candidates(runtime.repository,journal,task,control.active_revision('MU'))
        assert {v['candidate_index'] for v in values}=={0,2}
        assert next(v for v in values if v['candidate_index']==2)['o2_disposition']=='RETRY_PENDING'
    finally:
        runtime.close()
