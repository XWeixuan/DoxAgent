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
    with pytest.raises(ValueError,match='ORIGINAL_ATTEMPT'):
        compiler.compile(retry.model_copy(update={'snapshot_id':'duplicate-second-owner'}))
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
            published_max_event_numeric_id=0,case_id=case.case_id) for i in range(4)]
        period=facts[0].maintenance_period_id
        with journal.transaction(expand=False) as db:
            # The expired payload is deliberately undecodable: SQL must exclude it.
            db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id='2000',payload_json='invalid' WHERE candidate_index=1")
            db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id='2000',o2_disposition='RETRY_PENDING',o2_retry_period_id=? WHERE candidate_index=2",(period,))
        task=journal.claim('maintain')
        task['inputs'].update(period235=True,period_start=period,cutoff=(journal.clock()+timedelta(seconds=1)).isoformat())
        with journal.transaction(expand=False) as db:
            db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id=NULL,created_at='2000-01-01T00:00:00+00:00',payload_json='invalid' WHERE candidate_index=3")
        expired=runtime.repository.expired_o2_candidates('MU',period)
        assert any(v.endswith(':1') for v in expired) and any(v.endswith(':3') for v in expired)
        values=freeze_candidates(runtime.repository,journal,task,control.active_revision('MU'))
        assert {v['candidate_index'] for v in values}=={0,2}
        assert next(v for v in values if v['candidate_index']==2)['o2_disposition']=='RETRY_PENDING'
    finally:
        runtime.close()


def test_failed_page_uses_next_period_once_without_stopping_maintenance(tmp_path, monkeypatch):
    import asyncio
    from datetime import timedelta
    from types import SimpleNamespace
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from tests.test_persistent_runtime_v2 import _source
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.maintenance import RuntimeMaintenance
    from doxagent.persistent_runtime_v2.o2_lifecycle import InvalidModelBundle

    runtime,journal,settings,control=maintenance_fixture(tmp_path)
    monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',lambda:journal.clock())
    with control._write() as db:db.execute('UPDATE maintenance_control SET enabled=0 WHERE id=1')
    calls=[]
    class Failing:
        operation='o2-bundle-validate'
        def __init__(self,repo):self.repo=repo
        async def run(self,**kw):
            batch=DeltaCompiler(self.repo).compile(kw['snapshot'])
            calls.append([a.attempt_no for a in batch.items])
            raise InvalidModelBundle('complete transport, invalid model output')
    try:
        case=runtime.execute_message(_source())
        fact=runtime.repository.allocate_provisional(ticker='MU',trading_date=case.trading_date,
            source_message_id=case.source.source_message_id,candidate_index=0,
            candidate=RuntimeFactCandidate(proposition='finite failure',assertion_state='ACTUAL'),
            published_max_event_numeric_id=0,case_id=case.case_id)
        m=RuntimeMaintenance(settings,runtime,journal,worker_factory=lambda:SimpleNamespace(),o2_factory=lambda repo,_:Failing(repo))
        task=journal.claim('maintain')
        cutoff=(journal.clock()+timedelta(seconds=1)).isoformat()
        task['inputs'].update(period235=True,period_start=fact.maintenance_period_id,cutoff=cutoff)
        result=asyncio.run(m(task));journal.finish(task,result=result)
        with runtime.repository._connect() as db:
            state=db.execute('SELECT o2_disposition,o2_retry_period_id FROM runtime_v2_candidates').fetchone()
        assert tuple(state)==('RETRY_PENDING',cutoff)
        journal.put_task('second','MU','MAINTENANCE',dict(task['inputs'],period_start=cutoff,cutoff=(journal.clock()+timedelta(days=1)).isoformat()))
        second=journal.claim('second')
        asyncio.run(m(second))
        with runtime.repository._connect() as db:
            state=db.execute('SELECT o2_disposition,daily_status FROM runtime_v2_candidates').fetchone()
        assert tuple(state)==('DROP_INVALID','PROCESSED')
        assert calls==[[1],[2]]
    finally:runtime.close()


def test_missed_period_drops_without_worker_or_model_preparation(tmp_path,monkeypatch):
    import asyncio
    from datetime import timedelta
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from tests.test_persistent_runtime_v2 import _source
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.maintenance import RuntimeMaintenance
    runtime,journal,settings,control=maintenance_fixture(tmp_path)
    monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',journal.clock)
    with control._write() as db:db.execute('UPDATE maintenance_control SET enabled=0 WHERE id=1')
    try:
        case=runtime.execute_message(_source())
        fact=runtime.repository.allocate_provisional(ticker='MU',trading_date=case.trading_date,source_message_id=case.source.source_message_id,candidate_index=0,candidate=RuntimeFactCandidate(proposition='missed period',assertion_state='ACTUAL'),published_max_event_numeric_id=0,case_id=case.case_id)
        with runtime.repository._connect() as db:db.execute("UPDATE runtime_v2_candidates SET payload_json='invalid'")
        later=journal.clock()+timedelta(days=3);journal.clock=lambda:later
        task=journal.claim('maintain');task['inputs'].update(period235=True,period_start=fact.maintenance_period_id,cutoff=fact.maintenance_end.isoformat())
        maintenance=RuntimeMaintenance(settings,runtime,journal,worker_factory=lambda:pytest.fail('expired task prepared worker'))
        assert asyncio.run(maintenance(task))['expired_period']
        with runtime.repository._connect() as db:
            assert tuple(db.execute('SELECT o2_disposition,daily_status FROM runtime_v2_candidates').fetchone())==('DROP_INVALID','PROCESSED')
    finally:runtime.close()


def test_engineering_recovery_deadline_never_grants_retry(tmp_path):
    from datetime import timedelta
    from types import SimpleNamespace
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from doxagent.persistent_runtime_v2.o2_lifecycle import failed_page
    runtime,journal,_,_=maintenance_fixture(tmp_path)
    repo=EventLibraryRepository(tmp_path/'engineering.sqlite3');snapshot=_snapshot();batch=DeltaCompiler(repo).compile(snapshot)
    task=journal.claim('maintain');task['inputs']['period235']=True
    try:
        assert failed_page(repo,runtime.repository,snapshot,task,SimpleNamespace(operation='o2-publish'),OSError('disk'),journal=journal) is None
        later=journal.clock()+timedelta(seconds=301);journal.clock=lambda:later
        outcomes=failed_page(repo,runtime.repository,snapshot,task,SimpleNamespace(operation='o2-publish'),OSError('disk'),journal=journal)
        assert set(outcomes.values())=={'DROP_INVALID'}
        assert repo.completed_batch_outcomes(batch)[0]
    finally:runtime.close()


@pytest.mark.asyncio
async def test_finite_worker_reuses_failed_identity_without_generation(tmp_path):
    from tests.test_persistent_runtime_worker_receipts import _Worker,_request
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.worker_receipts import ReceiptWorker
    journal=RuntimeJournal(tmp_path/'runtime.db');worker=_Worker();request=_request('gpt-6-luna','same-attempt')
    durable=ReceiptWorker(worker,journal,'finite',retry_failed=False)
    first=await durable.run(request);second=await durable.run(request)
    assert first.job_id==second.job_id and len(worker.requests)==1
    assert journal.get('worker_generation',durable.last_identity) is None


def test_paid_publication_survives_ack_crash_without_second_model_call(tmp_path,monkeypatch):
    import asyncio
    from datetime import timedelta
    from types import SimpleNamespace
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from tests.test_persistent_runtime_v2 import _source
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.maintenance import RuntimeMaintenance
    from doxagent.persistent_runtime_v2.journal import MaintenancePhaseFailure
    from doxagent.event_library.contracts import CanonicalRevisionBundle,CanonicalEventRevision
    from doxagent.event_library.importer import RevisionBundleImporter
    runtime,journal,settings,control=maintenance_fixture(tmp_path)
    monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',journal.clock)
    with control._write() as db:db.execute('UPDATE maintenance_control SET enabled=0 WHERE id=1')
    calls=[]
    class Paid:
        async def run(self,**kw):
            calls.append(kw['run_id']);batch=DeltaCompiler(self.repo).compile(kw['snapshot'])
            event=CanonicalEventRevision.model_validate(dict(event_id='T1',ticker='MU',title='Verified finite fact',event_type='OTHER_CORPORATE_EVENT',occurred_at='2026-09-08',occurrence_time_precision='DAY',canonical_summary='Micron announced a verified finite fact.',known_event_summary='On 2026-09-08 Micron announced a verified finite fact.',is_important=False,include_in_reference_view=False,facts=[dict(fact_id='TF1',proposition='Micron announced a verified finite fact.',assertion_state='ACTUAL',consumes_delta_ids=['D1'])]))
            publication,outcome=RevisionBundleImporter(self.repo).import_and_publish(CanonicalRevisionBundle(run_id=kw['run_id'],ticker='MU',base_library_version=batch.base_library_version,delta_batch_ids=[batch.batch_id],event_revisions=[event]))
            return batch,publication,outcome,{}
        def __init__(self,repo):self.repo=repo
    try:
        case=runtime.execute_message(_source())
        fact=runtime.repository.allocate_provisional(ticker='MU',trading_date=case.trading_date,source_message_id=case.source.source_message_id,candidate_index=0,candidate=RuntimeFactCandidate(proposition='Micron announced a verified finite fact.',assertion_state='ACTUAL'),published_max_event_numeric_id=0,case_id=case.case_id)
        task=journal.claim('maintain');task['inputs'].update(period235=True,period_start=fact.maintenance_period_id,cutoff=(journal.clock()+timedelta(seconds=1)).isoformat())
        maintenance=RuntimeMaintenance(settings,runtime,journal,worker_factory=lambda:SimpleNamespace(),o2_factory=lambda repo,_:Paid(repo))
        mark=runtime.repository.mark_daily_records_processed
        monkeypatch.setattr(runtime.repository,'mark_daily_records_processed',lambda **_:(_ for _ in ()).throw(OSError('ACK interrupted')))
        with pytest.raises(MaintenancePhaseFailure,match='ACK interrupted'):asyncio.run(maintenance(task))
        with runtime.repository._connect() as db:assert tuple(db.execute('SELECT o2_disposition,daily_status FROM runtime_v2_candidates').fetchone())==('PUBLISHED_FACT','PENDING')
        monkeypatch.setattr(runtime.repository,'mark_daily_records_processed',mark)
        assert asyncio.run(maintenance(task))['reconciled']
        with runtime.repository._connect() as db:assert db.execute('SELECT daily_status FROM runtime_v2_candidates').fetchone()[0]=='PROCESSED'
        assert len(calls)==1
    finally:runtime.close()


def test_cleanup_is_idempotent_keeps_fresh_and_hands_off_only_unfinished(tmp_path,monkeypatch):
    import sqlite3
    from datetime import timedelta
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from tests.test_persistent_runtime_v2 import _source
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.daily import RuntimeDeltaBatchAdapter
    from doxagent.persistent_runtime_v2.o2_cleanup import cleanup
    runtime,journal,settings,control=maintenance_fixture(tmp_path)
    monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',journal.clock)
    try:
        case=runtime.execute_message(_source());facts=[]
        for i in range(4):
            facts.append(runtime.repository.allocate_provisional(ticker='MU',trading_date=case.trading_date,source_message_id=case.source.source_message_id,candidate_index=i,candidate=RuntimeFactCandidate(proposition=f'cleanup fact {i}',assertion_state='ACTUAL'),published_max_event_numeric_id=0,case_id=case.case_id))
        library=EventLibraryRepository(tmp_path/'events/US/MU/event_library.sqlite3')
        snapshot=RuntimeDeltaBatchAdapter(runtime.repository).freeze(ticker='MU',trading_date=case.trading_date,candidates=facts[:2],as_of=journal.clock())
        batch=DeltaCompiler(library).compile(snapshot)
        keep=next(a for a in batch.items if a.runtime_atomic_id.endswith(':0'))
        with library._write() as db:
            db.execute("INSERT INTO runtime_atomic_mappings(runtime_scope,runtime_atomic_id,runtime_atomic_version,runtime_signature,disposition,last_delta_batch,updated_at) VALUES(?,?,?,?,'KEEP_PENDING',?,?)",(batch.runtime_scope,keep.runtime_atomic_id,keep.runtime_atomic_version,keep.runtime_signature,batch.batch_id,journal.clock().isoformat()))
        with library._write() as db:
            db.execute("INSERT INTO runtime_atomic_mappings VALUES(?, 'already-acked-keep',1,'historical','KEEP_PENDING',NULL,NULL,?,?)",(batch.runtime_scope,batch.batch_id,journal.clock().isoformat()))
        with runtime.repository._connect() as db:
            db.execute("UPDATE runtime_v2_candidates SET created_at='2000-01-01T00:00:00+00:00' WHERE candidate_index<3")
            db.execute("UPDATE runtime_v2_candidates SET maintenance_period_id=NULL WHERE candidate_index=3")
        journal.put_task('old','MU','MAINTENANCE',dict(day='2000-01-01',cutoff='2000-01-02T00:00:00+00:00',scope='SUPPLEMENTAL'))
        # Production-shaped paths, copied SQLite contents including native blobs.
        (tmp_path/'runtime').mkdir();(tmp_path/'initialization').mkdir()
        for source,dest in [(journal.path,tmp_path/'runtime/runtime.sqlite3'),(control.path,tmp_path/'initialization/control.sqlite3')]:
            with sqlite3.connect(source) as src,sqlite3.connect(dest) as target:src.backup(target)
        preview=cleanup(tmp_path,journal.clock())
        assert [(x['drop'],x['fresh'],len(x['legacy_final_ids'])) for x in preview['tickers']]==[(2,1,1)]
        first=cleanup(tmp_path,journal.clock(),apply=True,highwater=preview['highwater'])
        again=cleanup(tmp_path,journal.clock(),apply=True,highwater=preview['highwater'])
        assert first['tickers'][0]['handoff_task']==again['tickers'][0]['handoff_task']
        with sqlite3.connect(tmp_path/'runtime/runtime.sqlite3') as db:
            states=db.execute('SELECT candidate_index,o2_disposition,daily_status,maintenance_period_id FROM runtime_v2_candidates ORDER BY candidate_index').fetchall()
            receipt=__import__('json').loads(db.execute('SELECT receipt FROM runtime_tasks WHERE id=?',(first['tickers'][0]['handoff_task'],)).fetchone()[0])
            assert len(receipt['legacy_final_ids'])==1
            assert db.execute("SELECT status FROM runtime_tasks WHERE id='old'").fetchone()[0]=='FAILED'
        assert states[0][1:3]==states[2][1:3]==('DROP_INVALID','PROCESSED')
        assert states[1][1:3]==(None,'PENDING')
        assert states[3][1:3]==(None,'PENDING') and states[3][3]
        with library._read() as db:
            assert db.execute("SELECT disposition FROM runtime_atomic_mappings WHERE runtime_atomic_id=?",(keep.runtime_atomic_id,)).fetchone()[0]=='DROP_INVALID'
            assert db.execute('SELECT count(*) FROM runtime_atomic_mappings').fetchone()[0]==2
            assert db.execute("SELECT count(*) FROM runtime_atomic_mappings WHERE disposition='KEEP_PENDING'").fetchone()[0]==0
        assert library.published_version('MU')==1
    finally:runtime.close()


def test_schema_migration_and_old_keep_receipt_hash_are_compatible(tmp_path):
    import json,hashlib,sqlite3
    from doxagent.event_library.repository import _json
    from doxagent.event_library.contracts import CanonicalRevisionBundle,PublicationResult
    repo=EventLibraryRepository(tmp_path/'events.db');batch=DeltaCompiler(repo).compile(_snapshot())
    bundle=CanonicalRevisionBundle(run_id='old-published',ticker='MU',base_library_version=0,delta_batch_ids=[batch.batch_id],residual_delta_resolutions=[dict(delta_id=a.delta_id,resolution='KEEP_PENDING') for a in batch.items])
    historical=bundle.model_dump(mode='json')
    for row in historical['residual_delta_resolutions']:row['resolution']='KEEP_PENDING'
    original_hash=hashlib.sha256(_json(historical).encode()).hexdigest()
    pub=PublicationResult(ticker='MU',base_library_version=0,published_library_version=0,delta_batch_ids=[batch.batch_id],batch_status='PARTIAL_PUBLISHED',applied_event_count=0,pending_delta_count=len(batch.items),dropped_delta_count=0,duplicate_delta_count=0)
    with repo._write() as db:db.execute('UPDATE delta_batches SET bundle_run_id=?,bundle_hash=?,source_bundle_hash=?,publication_json=? WHERE batch_id=?',(bundle.run_id,original_hash,original_hash,pub.model_dump_json(),batch.batch_id))
    assert repo.prior_publication(bundle)==pub
    assert all(r['resolution']=='DROP_INVALID' for r in bundle.model_dump(mode='json')['residual_delta_resolutions'])
    # Reopening a deployed v5 file replaces the old identity index only once.
    with sqlite3.connect(repo.path) as db:
        db.execute('DROP INDEX idx_delta_runtime_identity')
        db.execute('CREATE UNIQUE INDEX idx_delta_runtime_identity ON delta_items(runtime_scope,runtime_atomic_id,runtime_atomic_version,runtime_signature)')
        db.execute('ALTER TABLE delta_items DROP COLUMN attempt_no');db.execute('PRAGMA user_version=5')
    EventLibraryRepository(repo.path);EventLibraryRepository(repo.path)
    with repo._read() as db:
        assert db.execute('PRAGMA user_version').fetchone()[0]==6
        assert 'attempt_no' in db.execute("SELECT sql FROM sqlite_master WHERE name='idx_delta_runtime_identity'").fetchone()[0]


def test_real_runner_retains_finite_policy_through_durable_wrapper(tmp_path):
    from types import SimpleNamespace
    from doxagent.event_library.service import EventLibraryService
    from doxagent.workflows.codex_event_library.remote_runner import RemoteEventLibraryInitializer,_resolve_phase_attempts
    from doxagent.workflows.codex_event_library.schema import EventLibraryRunStage
    runner=RemoteEventLibraryInitializer(worker=SimpleNamespace(retry_failed=False),workspace=None,service=EventLibraryService(EventLibraryRepository(tmp_path/'events.db')),local_workspace_root=tmp_path/'work')
    assert runner.retry_failed is False
    phases=[dict(attempt_id='o2-map',stage=EventLibraryRunStage.BUILD_CANDIDATE_MAP,delta_ids=['D1'],skill_asset='test',prior_attempt_paths=[])]
    resolved=_resolve_phase_attempts(phases,completed=[],failed_attempt_id='o2-map',retry_failed=runner.retry_failed)
    assert resolved[0]['attempt_id']=='o2-map'


def test_history_is_not_decoded_or_sorted_into_normal_input(tmp_path,monkeypatch):
    import time
    from datetime import timedelta
    from tests.test_runtime_orchestration_recovery import maintenance_fixture
    from tests.test_persistent_runtime_v2 import _source
    from doxagent.persistent_runtime_v2.schema import RuntimeFactCandidate
    from doxagent.persistent_runtime_v2.normal_o2 import freeze_candidates
    runtime,journal,_,control=maintenance_fixture(tmp_path)
    monkeypatch.setattr('doxagent.persistent_runtime_v2.repository.utc_now',journal.clock)
    try:
        case=runtime.execute_message(_source())
        fact=runtime.repository.allocate_provisional(ticker='MU',trading_date=case.trading_date,source_message_id=case.source.source_message_id,candidate_index=0,candidate=RuntimeFactCandidate(proposition='only fresh input',assertion_state='ACTUAL'),published_max_event_numeric_id=0,case_id=case.case_id)
        with runtime.repository._connect() as db:
            db.executemany("INSERT INTO runtime_v2_candidates(candidate_identity,provisional_event_id,ticker,trading_date,source_message_id,candidate_index,runtime_signature,payload_json,created_at,maintenance_period_id) VALUES(?,?,'MU','2000-01-01','old',0,'old','invalid','2000-01-01T00:00:00+00:00','2000')",[(f'old-{i}',f'PVL-{i}') for i in range(65424)])
            plan=[r[3] for r in db.execute("EXPLAIN QUERY PLAN SELECT candidate_identity FROM runtime_v2_candidates INDEXED BY runtime_o2_fresh WHERE ticker=? AND daily_status='PENDING' AND o2_disposition IS NULL AND maintenance_period_id=? ORDER BY created_at,candidate_identity LIMIT 100",('MU',fact.maintenance_period_id))]
        assert any('SEARCH' in v and 'runtime_o2_fresh' in v for v in plan)
        assert not any('TEMP B-TREE' in v for v in plan)
        task=journal.claim('maintain');task['inputs'].update(period235=True,period_start=fact.maintenance_period_id,cutoff=(journal.clock()+timedelta(seconds=1)).isoformat())
        began=time.perf_counter();selected=freeze_candidates(runtime.repository,journal,task,control.active_revision('MU'));elapsed=time.perf_counter()-began
        assert len(selected)==1 and selected[0]['candidate']['proposition']=='only fresh input'
        print(f'65424 expired payloads excluded; freeze_ms={elapsed*1000:.3f}; plan={plan}')
    finally:runtime.close()


@pytest.mark.asyncio
async def test_real_runner_does_not_pay_for_artifact_repair_in_finite_mode(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from doxagent.event_library.service import EventLibraryService
    from doxagent.workflows.codex_event_library.remote_runner import RemoteEventLibraryInitializer
    from doxagent.event_library.bundle_io import RevisionBundleIO
    from doxagent.persistent_runtime_v2.o2_lifecycle import InvalidModelBundle
    runner=RemoteEventLibraryInitializer(worker=SimpleNamespace(retry_failed=False),workspace=None,service=EventLibraryService(EventLibraryRepository(tmp_path/'events.db')),local_workspace_root=tmp_path/'work')
    monkeypatch.setattr(RevisionBundleIO,'load_tolerant',lambda *_:(_ for _ in ()).throw(ValueError('valid transport but invalid model JSON')))
    async def repair(**_):pytest.fail('extra paid repair turn')
    monkeypatch.setattr(runner,'_execute_repair',repair)
    with pytest.raises(InvalidModelBundle):
        await runner._validate_with_repairs(run_id='finite',manifest=SimpleNamespace(),bundle_dir=tmp_path,bundle_remote_prefix='bundle',cutoff_at=_snapshot().as_of,thread_id=None,completed=[],mode='INCREMENTAL',reported_result=None)


def test_late_bundle_cannot_reopen_terminal_drop(tmp_path):
    from tests.test_event_library_foundation import _copy_bundle
    from doxagent.event_library.bundle_io import RevisionBundleIO
    from doxagent.event_library.importer import RevisionBundleImporter
    from doxagent.event_library.repository import EventLibraryError
    repo=EventLibraryRepository(tmp_path/'events.db');batch=DeltaCompiler(repo).compile(_snapshot())
    repo.settle_failed_attempt(batch,retry=False)
    bundle=RevisionBundleIO.load(_copy_bundle(tmp_path/'bundle',batch.batch_id))
    with pytest.raises(EventLibraryError,match='COMPLETED_DELTA'):
        RevisionBundleImporter(repo).import_and_publish(bundle)
    assert repo.published_events('MU')==[]
    assert set(repo.settle_failed_attempt(batch,retry=True).values())=={'DROP_INVALID'}


def test_engineering_journal_retries_are_absolute_and_not_auto_resurrected(tmp_path):
    from datetime import UTC,datetime,timedelta
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal,MaintenancePhaseFailure
    from doxagent.persistent_runtime_v2.maintenance_recovery import recover_failed
    now=[datetime(2026,12,7,12,tzinfo=UTC)];journal=RuntimeJournal(tmp_path/'runtime.db',clock=lambda:now[0])
    journal.put_task('finite','MU','MAINTENANCE',dict(period235=True))
    task=journal.claim('finite');error=MaintenancePhaseFailure('original artifact recovery',phase='o2-publish',code='ValueError',scope='phase',retryable=False)
    journal.fail(task,error)
    first=journal.get_task('finite');until=first['receipt']['o2_local_until']
    assert first['status']=='PENDING'
    now[0]+=timedelta(seconds=301)
    task=journal.claim('finite');journal.fail(task,error)
    final=journal.get_task('finite')
    assert final['status']=='FAILED' and final['receipt']['o2_local_until']==until
    assert final['receipt']['maintenance_retired']
    recover_failed(journal,'MU')
    assert journal.get_task('finite')['status']=='FAILED'


def test_terminal_failed_batch_uses_existing_native_retirement_owner(tmp_path):
    from datetime import UTC,datetime,timedelta
    from doxagent.event_library.lifecycle import collect_batches
    repo=EventLibraryRepository(tmp_path/'events.db');batch=DeltaCompiler(repo).compile(_snapshot())
    repo.settle_failed_attempt(batch,retry=False)
    result=collect_batches(repo,now=datetime.now(UTC)+timedelta(days=2),is_live=lambda _:False,limit=10)
    assert result and result[0]['batch']==batch.batch_id
    with repo._read() as db:
        assert db.execute('SELECT count(*) FROM event_batch_retirements').fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM delta_items WHERE payload_json<>'{}'").fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM runtime_atomic_mappings').fetchone()[0]==len(batch.items)
