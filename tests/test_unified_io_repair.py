"""Cost and failure contracts from the Oct 29 physical-I/O regression."""
import asyncio
import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from unittest.mock import AsyncMock


def test_hot_state_queries_cover_history_without_payload_reads(tmp_path):
    from doxagent.codex_worker.job_store import JobStore
    from doxagent.codex_worker.w3_ready import W3ReadySlots
    from doxagent.site_strategy.governance_repository import migrate_governance

    jobs=SimpleNamespace(store=JobStore(tmp_path))
    W3ReadySlots(jobs,None,None,None)
    with closing(jobs.store.connect()) as db:
        db.executemany("INSERT INTO w3_ready_slots(id,scope,config,state,run_id) VALUES(?,? ,?,'USED',?)",
            [(str(i),'s','x'*4096,str(i)) for i in range(3000)])
        sql="SELECT id,thread_id FROM w3_ready_slots WHERE state='READY'"
        plan=' '.join(r[3] for r in db.execute('EXPLAIN QUERY PLAN '+sql))
        assert 'COVERING INDEX w3_ready_state_scope' in plan
        steps=[]
        db.set_progress_handler(lambda: steps.append(1) and 0,100)
        assert db.execute(sql).fetchall()==[]
        assert len(steps)<10
        db.set_progress_handler(None,0)
    with sqlite3.connect(tmp_path/'targets.db') as db:
        migrate_governance(db)
        db.executemany('INSERT INTO owned_browser_targets VALUES(?,?,?,?,?,?,?,?)',
            [(str(i),'public','old',None,'BUSINESS','CLOSED','x'*4096,'2026-10-29') for i in range(3000)])
        sql="SELECT data_json FROM owned_browser_targets WHERE identity_id=? AND browser_instance_id=? AND state NOT IN ('CLOSED','LOST')"
        plan=' '.join(r[3] for r in db.execute('EXPLAIN QUERY PLAN '+sql,('public','old')))
        assert 'owned_target_active_instance' in plan
        steps=[]
        db.set_progress_handler(lambda: steps.append(1) and 0,100)
        assert db.execute(sql,('public','old')).fetchall()==[]
        assert len(steps)<10


async def test_http_wait_does_not_hold_source_or_publisher_capacity():
    from doxagent.message_bus_v2.publisher_http import joint_permits
    from doxagent.message_bus_v2.scheduler import SchedulerGroupLimiter
    from doxagent.message_bus_v2.schema import SchedulerConstraints
    source=SchedulerGroupLimiter(SchedulerConstraints(max_concurrency=2,minimum_request_gap_seconds=0))
    publisher,role=asyncio.Semaphore(2),asyncio.Semaphore(0)
    entered=[]
    async def request():
        async with joint_permits(publisher,role,source=source):
            entered.append(True)
    task=asyncio.create_task(request())
    await asyncio.sleep(.01)
    assert source._semaphore._value==2 and publisher._value==2
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    role.release()
    await request()
    assert entered==[True] and publisher._value==source._semaphore._value==2


async def test_controller_failure_does_not_drain_healthy_native(monkeypatch):
    from doxagent.site_strategy.service import SiteStrategyService
    from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient
    service=object.__new__(SiteStrategyService)
    service._native_drains={}
    stop=AsyncMock()
    service.runtime=SimpleNamespace(supervisor_socket='/unused',controller_id='owner',
        browser_runtimes=SimpleNamespace(stop_identity=stop))
    condition=asyncio.Condition()
    service.profile_use=SimpleNamespace(_profile_condition=lambda _:condition)
    def unwanted(*args):pytest.fail('healthy native entered profile drain')
    service.repository=SimpleNamespace(get_profile=unwanted)
    probe=AsyncMock(return_value={'running':True,'cdp_ready':True,'instance_id':'same-native'})
    monkeypatch.setattr(ChromeSupervisorClient,'_request',probe)
    identity=SimpleNamespace(identity_id='investing-backup',profile_id='investing-backup')
    service._schedule_native_drain(identity)
    await service._native_drains[identity.identity_id]
    stop.assert_not_awaited()
    assert probe.await_args.args[0]=='probe'


async def test_anonymous_context_has_no_persistent_target_or_identity_events():
    from doxagent.site_strategy.public_runtime import PublicContexts
    from doxagent.site_strategy.schema import BrowserIdentitySpec,ProxyEgress
    identity=BrowserIdentitySpec(identity_id='publisher-example',profile_id='public',egress_id='public')
    egress=ProxyEgress(egress_id='public',endpoint='http://127.0.0.1:1080',node_ref='n',node_fingerprint='n',listener_port=1080)
    context=SimpleNamespace(new_page=AsyncMock(return_value=object()),close=AsyncMock())
    entry=SimpleNamespace(active_pages=0,instance_id='actual',egress=egress,cdp=None,
        context=SimpleNamespace(browser=SimpleNamespace(new_context=AsyncMock(return_value=context))))
    owner=SimpleNamespace(event=AsyncMock(side_effect=AssertionError('anonymous target persisted')))
    pool=SimpleNamespace(start=AsyncMock(),_entry=AsyncMock(return_value=entry),target_owner=owner)
    lease=await PublicContexts(pool).page(identity,egress)
    assert entry.active_pages==1
    await lease.__aexit__()
    assert entry.active_pages==0 and lease.provenance.instance_id=='public:actual'
    owner.event.assert_not_awaited()


def test_native_cache_skips_repeat_stat_and_preserves_copy_boundary(tmp_path,monkeypatch):
    from doxagent.v2_read.native_content import NativeContent, MARKER
    codec=NativeContent(tmp_path/'db',cache_bytes=200000)
    value={'body':'business '*3000}
    raw=json.dumps(value).encode()
    identity=codec.files.put(raw)
    ref={MARKER:identity,'bytes':len(raw)}
    assert codec.decode(ref)==value
    monkeypatch.setattr(codec.files,'read_all',lambda *_: pytest.fail('immutable cache reread'))
    original=Path.stat
    def no_cas_stat(path,*args,**kwargs):
        if 'native-files' in str(path):pytest.fail('cached CAS stat')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'stat',no_cas_stat)
    changed=codec.decode(ref)
    changed['body']='modified'
    assert codec.decode(ref)==value


def test_gc_delete_claim_blocks_late_reference_outside_writer(tmp_path,monkeypatch):
    from doxagent.v2_read.repository import ReadStore
    from doxagent.v2_read.maintenance import collect
    from doxagent.v2_read.artifact_registry import collect_diagnostics
    store=ReadStore(tmp_path/'read.db');store.migrate()
    blob={'output':'x'*20000}
    record=dict(kind='native:runtime_v2_turns',ticker='MU',id='one',data=blob)
    store.ingest('s','1',[record])
    store.ingest('s','2',[{**record,'data':None}])
    now=datetime.now(UTC)+timedelta(hours=1)
    collect(store,now=now,budget=2)
    original=Path.replace
    checked=[]
    def race(source,target):
        if source.parent.parent.name=='native-files':
            with pytest.raises(sqlite3.IntegrityError,match='ARTIFACT_RECLAIM_IN_PROGRESS'):
                store.ingest('s','race',[record])
            checked.append(True)
        return original(source,target)
    monkeypatch.setattr(Path,'replace',race)
    assert collect_diagnostics(store,now=now)
    assert checked
    collect_diagnostics(store,now=now)
    store.ingest('s','3',[record])
    assert store.get(record['kind'],'MU','one')==blob


def test_gc_skips_held_first_candidate_and_revisits_after_release(tmp_path):
    from doxagent.v2_read.repository import ReadStore
    from doxagent.v2_read.artifact_registry import collect_diagnostics
    store=ReadStore(tmp_path/'read.db');store.migrate()
    now=datetime.now(UTC)
    ids=[]
    for n in ('a','b'):
        ref=store.content_codec.files.put((n*20000).encode())
        ids.append(ref)
        with store.connect(write=True) as db:
            db.execute("INSERT INTO artifact VALUES(?,?,0,'json-chunks-v1',?,'SERVING',?,NULL,'LIVE')",
                (ref,ref,f'native-files/{ref[:2]}/{ref}',now.isoformat()))
            db.execute('INSERT INTO serving_content_exit VALUES(?)',(ref,))
    ids.sort()
    with store.connect(write=True) as db:
        db.execute("INSERT INTO retention_hold VALUES('ID',?,'test',NULL)",(ids[0],))
    assert not collect_diagnostics(store,now=now,limit=1)
    assert collect_diagnostics(store,now=now,limit=1)
    with store.connect(write=True) as db:
        db.execute("UPDATE retention_hold SET released_at=?",(now.isoformat(),))
    for _ in range(6):collect_diagnostics(store,now=now,limit=1)
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM artifact WHERE state='DELETED'").fetchone()[0]==2


async def test_stale_compilation_is_not_implicit_revocation(tmp_path):
    from tests.test_message_collection_plane import setup_plane
    from doxagent.message_bus_v2.collection_plane.worker import SnapshotGate
    _,_,collector,_,_=setup_plane(tmp_path)
    await collector.refresh(seeds=True)
    collector.config.at=(datetime.now(UTC)-timedelta(minutes=3)).isoformat()
    source,bindings,_,_=next(iter(collector.desired.values()))
    SnapshotGate(collector,source,bindings).check()
    collector.config.override={'enabled':True,'expires_at':(datetime.now(UTC)-timedelta(seconds=1)).isoformat()}
    collector.config.realtime=False
    from doxagent.message_bus_v2.collection_override import CollectionStopped
    with pytest.raises(CollectionStopped):SnapshotGate(collector,source,bindings).check()


def test_finnhub_release_migration_is_idempotent_and_preserves_business_config(tmp_path):
    from tests.test_content_enrichment_hub import _setup
    from doxagent.message_bus_v2.collection_plane.install import migrate_http_capacity
    repo,_,source,binding=_setup(tmp_path)
    source=source.model_copy(update={'scheduler_constraints':source.scheduler_constraints.model_copy(
        update={'capacity_mode':'fixed','max_concurrency':1})})
    repo.save_source(source)
    migrate_http_capacity(repo)
    updated=repo.get_source(source.source_id)
    assert updated.version==source.version+1
    assert updated.scheduler_constraints.max_concurrency==2
    assert updated.scheduler_constraints.minimum_request_gap_seconds==source.scheduler_constraints.minimum_request_gap_seconds
    assert updated.default_parameters==source.default_parameters
    assert repo.get_binding(binding.binding_id)==binding
    migrate_http_capacity(repo)
    assert repo.get_source(source.source_id)==updated


async def test_first_body_capability_result_preserves_provider_floor_and_first_failure(tmp_path,monkeypatch):
    from tests.test_content_enrichment_hub import _setup,_message,_GovernedExtractor
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.monitoring.media_enrichment import MediaExtractionResult,FetchAttempt
    from doxagent.message_bus_v2.schema import utc_now
    repo,bus,source,binding=_setup(tmp_path)
    bus.live_queue=LiveQueue(bus);live=bus.live_queue.repository
    rows=live.prepare_input(source,[(binding.binding_id,binding.ticker,0)],[_message(88118)],
        observed_at=utc_now().isoformat(),unit='HEAD')
    live.accept(rows)
    class Deferred:
        async def extract(self,record):
            return MediaExtractionResult(record=record,reason='site_recovery_pending',
                attempts=[FetchAttempt('browser',record.url,reason='site_recovery_pending',retry_after_seconds=60)])
    hub=ContentEnrichmentHub(repo,bus,extractor=Deferred())
    before=utc_now()
    assert await hub.run_once()==1
    row=live.get(rows[0]['key'])
    assert row['state']=='READY' and row['work_kind']=='new_article'
    assert datetime.fromisoformat(row['next_check_at'])>=before+timedelta(seconds=60)
    assert row['initial_outcome']=='UNAVAILABLE' and row['initial_result_at']
    first_result=row['initial_result_at']
    with repo.transaction() as db:db.execute("UPDATE live_articles SET next_check_at=?",(before.isoformat(),))
    live.enqueue_checks()
    assert live.get(rows[0]['key'])['work_kind']=='capability_resume'
    await hub.close()
    hub=ContentEnrichmentHub(repo,bus,extractor=_GovernedExtractor())
    assert await hub.run_once()==1
    row=live.get(rows[0]['key'])
    assert row['outcome']=='FULL' and row['initial_outcome']=='UNAVAILABLE'
    assert row['initial_result_at']==first_result and row['fetch_round']==1
    initial=row['initial_result_at']
    with repo.transaction() as db:db.execute("UPDATE live_articles SET next_check_at='2000-01-01'")
    live.enqueue_checks()
    assert live.get(rows[0]['key'])['initial_result_at']==initial
    await hub.close()


async def test_joint_http_queue_makes_progress_under_sustained_contention():
    from doxagent.message_bus_v2.publisher_http import joint_permits
    publisher = asyncio.Semaphore(2)
    global_slots = asyncio.Semaphore(5)
    completed = []
    async def request(n):
        async with joint_permits(publisher, global_slots):
            await asyncio.sleep(.001)
            completed.append(n)
    await asyncio.wait_for(asyncio.gather(*(request(n) for n in range(40))), 2)
    assert len(completed) == 40
    assert publisher._value == 2 and global_slots._value == 5


@pytest.mark.parametrize('method',['_resolve_request','_shared_key','_cache_key','_profile'])
async def test_registry_resolve_request_can_provision_missing_publisher(tmp_path,method):
    from doxagent.site_strategy.repository import SiteStrategyRepository
    from doxagent.site_strategy.storage import registry_io
    from doxagent.site_strategy.schema import ProxyEgress
    repository = SiteStrategyRepository(tmp_path / 'site.sqlite3')
    class Service:
        def __init__(self): self.repository = repository
        def _resolve_request(self):
            self.repository.upsert_egress(ProxyEgress(egress_id='new',endpoint='http://127.0.0.1:1080',node_ref='n',node_fingerprint='n',listener_port=1080))
            return self.repository.get_egress('new')
    try:
        Service._resolve_request.__name__ = method
        setattr(Service,method,Service._resolve_request)
        assert (await registry_io(getattr(Service(),method))).egress_id == 'new'
    finally:
        repository.close()


async def test_joint_http_multiple_publishers_and_sources_finish_without_slot_leak():
    from doxagent.message_bus_v2.publisher_http import joint_permits
    from doxagent.message_bus_v2.scheduler import SchedulerGroupLimiter
    from doxagent.message_bus_v2.schema import SchedulerConstraints
    global_slots = asyncio.Semaphore(5)
    publishers = [asyncio.Semaphore(2) for _ in range(6)]
    sources = [SchedulerGroupLimiter(SchedulerConstraints(max_concurrency=2,minimum_request_gap_seconds=.001)) for _ in range(4)]
    completed = []
    async def request(n):
        async with joint_permits(publishers[n % 6],global_slots,source=sources[n % 4]):
            await asyncio.sleep(.001)
            completed.append(n)
    await asyncio.wait_for(asyncio.gather(*(request(n) for n in range(100))),3)
    assert len(completed) == 100
    assert global_slots._value == 5
    assert all(p._value == 2 for p in publishers)
    assert all(s._semaphore._value == 2 for s in sources)


async def test_completed_legacy_migration_never_reads_old_body_queue():
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    hub = object.__new__(ContentEnrichmentHub)
    hub._legacy_migrated = True
    hub.live = SimpleNamespace(claim=AsyncMock(return_value=[]),background_active=AsyncMock(side_effect=AssertionError('legacy JSON read')))
    hub.bus = SimpleNamespace(storage=SimpleNamespace(read=AsyncMock(side_effect=AssertionError('redundant background scan'))))
    assert await hub._claim_jobs(limit=2,now=datetime.now(UTC)) == []
    hub.live.claim.assert_awaited_once_with(2)


async def test_bloom_official_feeds_use_verified_light_transport_only_for_exact_host():
    from contextlib import asynccontextmanager
    from doxagent.message_bus_v2.adapters import NewswireRSSAdapter
    @asynccontextmanager
    async def permit(): yield
    response = SimpleNamespace(text='<rss><channel/></rss>',raise_for_status=lambda:None)
    adapter = NewswireRSSAdapter(SimpleNamespace(monitoring_rss_user_agent='test',tool_http_timeout_seconds=8),None)
    adapter._bloom_clients = SimpleNamespace(request=AsyncMock(return_value=response))
    adapter._text = AsyncMock(return_value='other feed')
    context = SimpleNamespace(binding=SimpleNamespace(source_parameters={}),request_permit=permit)
    url='https://investor.bloomenergy.com/rss/presentation.aspx'
    assert await adapter._feed_text(context,url) == response.text
    adapter._bloom_clients.request.assert_awaited_once()
    assert await adapter._feed_text(context,'https://investor.bloomenergy.com.other.test/rss/x') == 'other feed'
    adapter._text.assert_awaited_once()


@pytest.mark.parametrize('table',['runtime_values','runtime_v2_effects'])
def test_formal_projection_honors_skipped_receipt_without_payload_or_store(table):
    from doxagent.v2_read.formal import FormalProjectors
    mapper = FormalProjectors(None)
    assert mapper({'table_name':table,'serving_skipped':True,'row':{},'seq':1}) == ([],[])


async def test_curl_complete_response_records_real_send_and_completion():
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    import threading
    from doxagent.message_bus_v2.publisher_http import PublisherSession
    from doxagent.message_bus_v2.poll_trace import REQUESTS,validate_listing
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Length','2')
            self.send_header('ETag','"one"')
            self.end_headers()
            self.wfile.write(b'{}')
        def log_message(self,*args): pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    events=[]
    token=REQUESTS.set(events)
    session=PublisherSession(trust_env=False,max_clients=1)
    try:
        r=await session.get(f'http://127.0.0.1:{server.server_port}/feed',timeout=3)
        assert r.status_code == 200 and r.content == b'{}'
        assert len(events) == 1
        assert events[0]['proof_basis'] == 'TRANSPORT_SEND'
        assert events[0]['response_received_at'] >= events[0]['request_started_at']
        assert events[0]['status_code'] == 200
        assert validate_listing(events) == events
    finally:
        await session.close()
        REQUESTS.reset(token)
        await asyncio.to_thread(server.shutdown)
        server.server_close()
        thread.join(timeout=2)


async def test_benzinga_parser_binds_single_ticker_response_without_old_events():
    from doxagent.message_bus_v2.adapters import BenzingaNewsAdapter
    from doxagent.message_bus_v2.poll_trace import REQUESTS,validate_listing
    adapter=BenzingaNewsAdapter(SimpleNamespace(benzinga_api_key='test',benzinga_news_base_url='https://example.test'),None)
    events=[{'physical_request_id':'old'}]
    async def response(*args,**kwargs):
        events.append({'physical_request_id':str(len(events)),'proof_basis':'TRANSPORT_SEND',
            'response_received_at':datetime.now(UTC).isoformat(),'status_code':200})
        return []
    adapter._json=AsyncMock(side_effect=response)
    token=REQUESTS.set(events)
    try:
        result=await adapter.poll(SimpleNamespace(window_cutoff=None,ticker='MU',requested_at=datetime.now(UTC)))
        assert adapter._json.await_count == 1
        assert result.acquisition_metadata['validated_request_ids'] == ['1']
        assert len(validate_listing(events,result.acquisition_metadata['validated_request_ids'])) == 1
    finally:REQUESTS.reset(token)


async def test_http_network_budget_starts_after_admission_and_still_bounds_execution():
    from doxagent.message_bus_v2.publisher_http import PublisherClients,http_budget
    class Session:
        broken=False
        async def request(self,*args,**kwargs):
            await asyncio.sleep(.02 if 'fast' in args[1] else .1)
            return SimpleNamespace(status_code=200)
        async def close(self): pass
    clients=PublisherClients(factory=Session)
    role=http_budget('collector');capacity=role._value
    for _ in range(capacity): await role.acquire()
    task=asyncio.create_task(clients.request('test','GET','https://fast.test',timeout=.05))
    await asyncio.sleep(.08)
    assert not task.done()
    for _ in range(capacity):role.release()
    assert (await asyncio.wait_for(task,.2)).status_code == 200
    with pytest.raises(TimeoutError):
        await clients.request('test','GET','https://slow.test',timeout=.05)
    assert role._value == capacity and clients.clients['test'].slots._value == 2
    await clients.close()


async def test_snapshot_reuse_preserves_actual_identity_worker_parallelism():
    from doxagent.site_strategy.identity_worker import Worker
    worker=Worker()
    worker.repository=SimpleNamespace(identity=SimpleNamespace(access=SimpleNamespace(max_concurrency=2)))
    both=asyncio.Event();release=asyncio.Event();entered=[]
    async def execute(command):
        entered.append(command['id'])
        if len(entered)==2:both.set()
        await release.wait()
        return {'status_code':200}
    worker.dispatch=AsyncMock(side_effect=execute)
    worker.send=AsyncMock()
    commands=[{'action':'execute','id':str(n)} for n in range(2)]
    tasks=[asyncio.create_task(worker.handle(command)) for command in commands]
    try:
        await asyncio.wait_for(both.wait(),1)
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert len(entered)==2
    assert all(call.args[0]['result']['stage_timings']['worker_command_wait_ms'] < 500 for call in worker.send.await_args_list)


async def test_globe_collector_head_never_self_defers_on_adapter_clock():
    from tests.test_message_bus_market_sources import context
    from doxagent.message_bus_v2.market_sources import GlobeNewswireSearchAdapter
    c=context('globenewswire_search',acquisition_unit='HEAD')
    c=c.model_copy(update={'checkpoint':{'queries':{'legacy-ticker':{'head_at':(c.requested_at-timedelta(seconds=10)).isoformat(),'done':True}}}})
    adapter=GlobeNewswireSearchAdapter(None)
    adapter._page=AsyncMock(return_value=([],'http'))
    result=await adapter.poll(c)
    assert adapter._page.await_count == 1
    assert result.acquisition_metadata['query_attempt_count'] == 1


async def test_sec_collector_head_always_revalidates_instead_of_reusing_ttl_result():
    from tests.test_sec_edgar import context,FakeHttp,submissions
    from doxagent.message_bus_v2.sec_edgar.adapter import SecEdgarAdapter
    http=FakeHttp(lambda _:json.dumps(submissions()).encode())
    adapter=SecEdgarAdapter(http)
    c=context().model_copy(update={'acquisition_unit':'HEAD'})
    first=await adapter.poll(c)
    next_c=c.model_copy(update={'checkpoint':first.next_checkpoint,'requested_at':c.requested_at+timedelta(seconds=30)})
    await adapter.poll(next_c)
    assert len(http.calls) == 2


@pytest.mark.parametrize('count',[9,10,20])
def test_physical_head_phases_are_even_and_ignore_tail_and_shared_roster_size(count):
    from doxagent.message_bus_v2.collection_plane.worker import balanced_phases
    source=SimpleNamespace(source_id='investorshub_ticker_news')
    binding=SimpleNamespace(polling=SimpleNamespace(target_interval_seconds=60))
    desired={(f'T{n}:source','HEAD'):[source,[binding],'HEAD',{}] for n in range(count)}
    first=balanced_phases(desired)
    times=sorted(v[0] for v in first.values())
    gaps=[b-a for a,b in zip(times,times[1:])]+[60+times[0]-times[-1]]
    assert all(abs(g-60/count)<.00001 for g in gaps)
    assert balanced_phases(dict(reversed(list(desired.items())))) == first
    desired[('old','TAIL:page')]=[source,[binding],'TAIL:page',{}]
    for row in desired.values():row[1]=[binding]*20
    assert balanced_phases(desired) == first


async def test_source_version_and_phase_membership_refresh_plan_without_losing_checkpoint(tmp_path):
    from tests.test_message_collection_plane import setup_plane
    repo,bus,worker,adapter,store=setup_plane(tmp_path)
    await worker.refresh(seeds=True)
    key=next(iter(worker.states))
    worker.states[key]['state']['checkpoint']={'anchor':'keep'}
    previous=worker.states[key]['generation']
    cfg=worker.config_loader()
    sid=key[0].split(':',1)[1]
    cfg.sources[sid]=cfg.sources[sid].model_copy(update={'version':cfg.sources[sid].version+1})
    await worker.refresh()
    assert worker.states[key]['generation'] != previous
    assert worker.states[key]['state']['checkpoint'] == {'anchor':'keep'}
    with store.connect() as db:
        latest=db.execute("SELECT source_version FROM cycles WHERE binding_id=? AND unit=? AND status='SCHEDULE' ORDER BY dispatch_at DESC LIMIT 1",key).fetchone()[0]
    assert latest == cfg.sources[sid].version
    previous=worker.states[key]['generation']
    binding=next(iter(cfg.bindings.values()))
    second=binding.model_copy(update={'binding_id':'SECOND:'+binding.source_id})
    cfg.bindings[second.binding_id]=second
    await worker.refresh()
    assert worker.states[key]['generation'] != previous
    assert worker.states[key]['state']['checkpoint'] == {'anchor':'keep'}


def test_yahoo_rss_tracking_query_is_same_article_without_collapsing_publisher_selectors():
    from doxagent.message_bus_v2.deduplication import article_url
    base='https://finance.yahoo.com/video/nasdaq-100-falls-ai-trade-144750708.html'
    assert article_url(base+'?.tsrc=rss') == article_url(base)
    assert article_url('https://other.test/story.html?.tsrc=business') != article_url('https://other.test/story.html')
    assert article_url(base+'?id=other') != article_url(base)


async def test_identity_controller_fingerprint_is_serialized_only_on_config_version_change(monkeypatch):
    import doxagent.site_strategy.worker_manager as module
    from doxagent.site_strategy.schema import BrowserIdentitySpec,ProxyEgress,digest_json
    identity=BrowserIdentitySpec(identity_id='test',profile_id='test',egress_id='e')
    egress=ProxyEgress(egress_id='e',endpoint='http://127.0.0.1:1080',node_ref='n',node_fingerprint='n',listener_port=1080)
    manager=object.__new__(module.IdentityWorkerManager)
    manager.repository=SimpleNamespace(get_identity=lambda _:identity)
    manager._locks={};manager._fingerprints={}
    process=SimpleNamespace(returncode=None,stdin=SimpleNamespace(is_closing=lambda:False))
    handle=module.WorkerHandle('test',1,process,digest_json([identity.model_dump(mode='json'),egress.generation]))
    manager.workers={'test':handle}
    calls=[]
    def fingerprint(value):calls.append(True);return digest_json(value)
    monkeypatch.setattr(module,'digest_json',fingerprint)
    assert await manager.ensure(identity,egress) is handle
    assert await manager.ensure(identity,egress) is handle
    assert len(calls)==1
    with pytest.raises(RuntimeError,match='identity_configuration_changed_requires_drain'):
        await manager.ensure(identity,egress.model_copy(update={'generation':egress.generation+1}))
    assert len(calls)==2
