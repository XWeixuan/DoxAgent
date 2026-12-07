"""Repeat-work and boundary regressions; no external providers or model calls."""
from dataclasses import replace
from types import SimpleNamespace
from datetime import date,timedelta
import asyncio
from unittest.mock import Mock

import pytest

from doxagent.persistent_runtime_v2.schema import RuntimeVersionPin,W4Assessment,RuntimeCaseStatus
from doxagent.persistent_runtime_v2.coordinator import RuntimeCoordinator
from doxagent.persistent_runtime_v2.schedule235 import market_round,market_clock,reconcile,filter_stream
from doxagent.persistent_runtime_v2.calendar import MarketCalendar
from tests.test_lightweight_runtime import light_runtime
from tests.test_closed_runtime_235 import now
from tests.test_persistent_runtime_v2 import _source


def pin_loader(service):
    original=service.input_snapshot_loader
    snapshot=original('MU')
    class Loader:
        def __init__(self):self.loads=0;self.pins=0
        def public_pin(self,ticker):
            self.pins+=1
            return RuntimeVersionPin(running_mode='LIGHTWEIGHT',activation_revision_id=snapshot.activation_revision_id,
                document1_run_id='d1',event_library_version=snapshot.index.version,provisional_snapshot_version=0)
        def __call__(self,ticker):self.loads+=1;return original(ticker)
    service.input_snapshot_loader=Loader()
    return service.input_snapshot_loader


def test_one_round_reuses_calendar_and_boundaries_but_next_reads_overrides(tmp_path,monkeypatch):
    service,journal,timer=light_runtime(tmp_path)
    owner=RuntimeCoordinator(service,journal)
    try:
        timer[0]=now('2026-12-06T15:00')
        snapshot=Mock(wraps=owner.calendar.snapshot);monkeypatch.setattr(owner.calendar,'snapshot',snapshot)
        with market_round(owner,timer[0]):
            market=market_clock(owner)
            for i in range(26):
                reconcile(owner,f'T{i}',timer[0])
                filter_stream(owner,f'T{i}',[],timer[0],head=0)
            assert market.closed_cycle.cache_info().misses==1
            assert market.maintenance_period.cache_info().misses==1
            journal.set('calendar_overrides','XNYS:2026-12-07',dict(is_session=False))
            assert market.closed_cycle(timer[0]).reopen==now('2026-12-06T18:00')
        with market_round(owner,timer[0]):
            assert market_clock(owner).closed_cycle(timer[0]).reopen==now('2026-12-07T18:00')
        assert snapshot.call_count==2
    finally:owner.close();service.close()


def test_mode_check_never_loads_research_context_when_pin_available(tmp_path):
    service,journal,_=light_runtime(tmp_path);loader=pin_loader(service);owner=RuntimeCoordinator(service,journal)
    try:
        for _ in range(26):assert owner.uses_235('MU')
        assert loader.loads==0 and loader.pins==1
    finally:owner.close();service.close()


@pytest.mark.parametrize('decision',['PASS','DROP','FAIL_OPEN'])
def test_closed_w4_pins_identity_only_and_w1_prepares_once(tmp_path,monkeypatch,decision):
    service,journal,timer=light_runtime(tmp_path);loader=pin_loader(service)
    import doxagent.persistent_runtime_v2.daily_index as daily
    freeze=Mock(wraps=daily.freeze_index);monkeypatch.setattr(daily,'freeze_index',freeze)
    try:
        timer[0]=now('2026-12-06T16:30');service.w4_enabled=True
        def w4(case):
            assert 'index' not in case.frozen_inputs and 'event_id_watermark' not in case.frozen_inputs
            if decision=='FAIL_OPEN':raise RuntimeError('temporary model failure')
            return W4Assessment(decision=decision,reason='filter')
        service._run_w4_hot=w4
        source=_source().model_copy(update={'message_bus_event_time':timer[0]})
        case=service.execute_message(source,mode='CLOSED',phase='W4')
        assert loader.loads==freeze.call_count==0
        if decision=='DROP':
            assert case.status==RuntimeCaseStatus.ADJUDICATED
        else:
            case=service.execute_message(source,mode='CLOSED',phase='W1')
            assert loader.loads==freeze.call_count==1
            assert case.w1_final is not None
            service.execute_message(source,mode='CLOSED',phase='W1')
            assert loader.loads==freeze.call_count==1
    finally:service.close()


def test_realtime_retains_w1_w4_parallelism_and_single_context_build(tmp_path,monkeypatch):
    from threading import Barrier
    service,journal,timer=light_runtime(tmp_path);loader=pin_loader(service)
    import doxagent.persistent_runtime_v2.daily_index as daily
    freeze=Mock(wraps=daily.freeze_index);monkeypatch.setattr(daily,'freeze_index',freeze)
    try:
        service.w4_enabled=True;barrier=Barrier(2);w1=service._run_w1_hot
        def run_w1(*args):barrier.wait(timeout=5);return w1(*args)
        def run_w4(case):barrier.wait(timeout=5);return W4Assessment(decision='PASS',reason='filter')
        service._run_w1_hot=run_w1;service._run_w4_hot=run_w4
        case=service.execute_message(_source())
        assert case.status==RuntimeCaseStatus.PENDING_W3
        assert loader.loads==freeze.call_count==1
    finally:service.close()


def selection_task(timer):
    return dict(id='s',ticker='MU',due_at=timer[0].isoformat(),inputs=dict(closed235=True,
        closed_cycle_id='closed-test',freeze_at=timer[0].isoformat(),day='2026-12-07'))


def test_empty_selection_freezes_minimal_snapshot_without_context(tmp_path):
    service,journal,timer=light_runtime(tmp_path);owner=RuntimeCoordinator(service,journal)
    timer[0]=now('2026-12-06T17:55')
    service.input_snapshot_loader=lambda _:pytest.fail('empty Selection loaded research')
    try:
        task=selection_task(timer);owner._freeze_selection(task);owner._freeze_selection(task)
        value=journal.get('selection_snapshot','s')
        assert value['candidate_ids']==[] and set(value)=={'candidate_ids','hash','cutoff'}
        assert len(__import__('json').dumps(value))<256
    finally:owner.close();service.close()


def test_selection_resume_keeps_first_frozen_ids_after_context_failure(tmp_path):
    service,journal,timer=light_runtime(tmp_path);owner=RuntimeCoordinator(service,journal)
    timer[0]=now('2026-12-06T17:55');loader=pin_loader(service);original=service.input_snapshot_loader
    class Once:
        public_pin=original.public_pin
        def __call__(self,ticker):
            if not getattr(self,'failed',False):self.failed=True;raise OSError('interrupted context')
            return original(ticker)
    service.input_snapshot_loader=Once()
    try:
        candidate=dict(candidate_id='one',ticker='MU',closed_cycle_id='closed-test',status='PENDING',
            origin_trade_eligible=True,created_at=(timer[0]-timedelta(seconds=1)).isoformat())
        journal.set('candidates','one',candidate);task=selection_task(timer)
        with pytest.raises(OSError):owner._freeze_selection(task)
        journal.set('candidates','backdated-late',dict(candidate,candidate_id='backdated-late'))
        owner._freeze_selection(task)
        value=journal.get('selection_snapshot','s')
        assert value['candidate_ids']==['one'] and value['active']
        assert loader.loads==1
    finally:owner.close();service.close()


def test_health_query_uses_active_index_and_preserves_oldest_due(tmp_path):
    service,journal,_=light_runtime(tmp_path)
    try:
        journal.put_task('pending','MU','CASE',{})
        journal.put_task('running','MU','CASE',{})
        journal.put_task('done','MU','CASE',{})
        with journal.transaction() as db:
            db.execute("UPDATE runtime_tasks SET status='RUNNING',due_at='2000' WHERE id='running'")
            db.execute("UPDATE runtime_tasks SET status='SUCCEEDED',due_at='1990' WHERE id='done'")
        sql="SELECT min(due_at) FROM runtime_tasks INDEXED BY runtime_tasks_recovery_active WHERE status IN ('PENDING','RUNNING') AND status='PENDING'"
        with journal.transaction(write=False) as db:
            assert db.execute(sql).fetchone()[0]==db.execute("SELECT min(due_at) FROM runtime_tasks WHERE status='PENDING'").fetchone()[0]
            assert any('runtime_tasks_recovery_active' in r[3] for r in db.execute('EXPLAIN QUERY PLAN '+sql))
    finally:service.close()


def test_identity_pin_reuses_metadata_without_invalidating_public_template(tmp_path):
    from doxagent.ticker_initialization.runtime_inputs import ActivatedRuntimeInputs
    control=SimpleNamespace(active_revision=lambda _:dict(revision_id='activation-2',running_mode='LIGHTWEIGHT',
        artifacts=dict(document1=dict(run_id='d1'),event_library=dict(version=7))))
    events=Mock();policies=Mock();loader=ActivatedRuntimeInputs(control,events,policies)
    public=loader.public_pin('MU');identity=loader.identity_pin('MU')
    assert public.activation_revision_id is None and identity.activation_revision_id=='activation-2'
    assert public.model_dump(exclude={'activation_revision_id'})==identity.model_dump(exclude={'activation_revision_id'})
    events.known_index.assert_not_called();policies.get_projection.assert_not_called()


def test_w1_rechecks_activation_with_pin_and_rebuilds_only_on_real_change(tmp_path):
    service,journal,timer=light_runtime(tmp_path);original=service.input_snapshot_loader
    base=original('MU')
    class Changed:
        def __init__(self):self.pins=0;self.loads=0
        def identity_pin(self,ticker):
            self.pins+=1
            version=2 if self.pins>=3 else 1
            return RuntimeVersionPin(running_mode='LIGHTWEIGHT',activation_revision_id=f'v{version}',
                document1_run_id='d1',event_library_version=version,provisional_snapshot_version=0)
        def __call__(self,ticker):
            self.loads+=1;version=2 if self.loads>=2 else 1
            return replace(base,index=base.index.model_copy(update={'version':version}),activation_revision_id=f'v{version}')
    loader=Changed();service.input_snapshot_loader=loader
    try:
        case=service.execute_message(_source(),phase='W1')
        assert loader.loads==2 and case.version_pin.activation_revision_id=='v2'
        assert case.frozen_inputs['w1_daily_index']['event_library_version']==2
    finally:service.close()


def test_calendar_snapshot_failure_does_not_block_existing_task_loop(tmp_path):
    service,journal,timer=light_runtime(tmp_path)
    owner=SimpleNamespace(calendar=SimpleNamespace(snapshot=lambda:(_ for _ in ()).throw(OSError('offline calendar'))))
    try:
        calls=[]
        with market_round(owner,timer[0]):calls.append('existing task dispatch')
        assert calls==['existing task dispatch']
    finally:service.close()


def test_w1_filtered_index_from_pin_never_builds_unused_full_index(tmp_path):
    service,journal,timer=light_runtime(tmp_path);snapshot=service.input_snapshot_loader('MU');loader=pin_loader(service)
    selected=Mock(side_effect=lambda ticker,version,day:snapshot.index.model_copy(update={'version':version}))
    service.known_events.filtered_index=selected
    try:
        case=service.execute_message(_source(),phase='W1')
        assert case.w1_final is not None and loader.loads==0
        selected.assert_called_once()
        service.execute_message(_source(),phase='W1')
        assert loader.loads==0 and selected.call_count==1
    finally:service.close()


def test_unspecified_round_time_uses_single_current_journal_time(tmp_path):
    from doxagent.persistent_runtime_v2.schedule235 import round_time
    service,journal,timer=light_runtime(tmp_path);owner=RuntimeCoordinator(service,journal)
    try:
        expected=timer[0]
        with market_round(owner,None):
            timer[0]+=timedelta(seconds=1)
            assert round_time(owner)==expected
        assert round_time(owner)==timer[0]
    finally:owner.close();service.close()


def test_legacy_public_pin_without_activation_keeps_full_check_fallback(tmp_path):
    service,journal,timer=light_runtime(tmp_path);loader=pin_loader(service);read=loader.public_pin
    loader.public_pin=lambda ticker:read(ticker).model_copy(update={'activation_revision_id':None})
    try:
        case=service.execute_message(_source(),phase='W1')
        assert case.w1_final is not None and case.version_pin.activation_revision_id=='light'
    finally:service.close()
