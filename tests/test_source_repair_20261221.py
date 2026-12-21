import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from doxagent.site_strategy import service as module
from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient
from tests.test_browser_recovery import setup
from tests import test_browser_recovery as base

@pytest.mark.asyncio
@pytest.mark.parametrize('responsive', [True, False])
async def test_failed_attach_checks_renderer_and_fences_exact_native(setup, monkeypatch, responsive):
    repo, service, store, scope=setup
    identity=repo.get_identity(scope.primary_identity_id)
    service.runtime=SimpleNamespace(supervisor_socket='/unused',controller_id='owner',browser_runtimes=SimpleNamespace(stop_identity=AsyncMock(return_value=True)))
    monkeypatch.setattr(ChromeSupervisorClient,'_request',AsyncMock(return_value={'running':True,'cdp_ready':True,'instance_id':'frozen','cdp_websocket_url':'ws://127.0.0.1/browser'}))
    probe=AsyncMock(return_value=responsive);monkeypatch.setattr(module,'_native_renderer_responsive',probe)
    service._schedule_native_drain(identity,probe_renderer=True)
    await service._native_drains[identity.identity_id]
    probe.assert_awaited_once()
    stop=service.runtime.browser_runtimes.stop_identity
    if responsive:stop.assert_not_awaited()
    else:stop.assert_awaited_once_with(identity,reason='unhealthy_native_graceful_recovery',expected_instance_id='frozen')
    assert repo.get_profile(identity.profile_id).operational_state.value=='AVAILABLE'

@pytest.mark.asyncio
@pytest.mark.parametrize('human', [True, False])
async def test_failed_attach_preserves_both_human_and_automatic_original(setup, monkeypatch,human):
    repo,service,store,scope=setup
    recovery,target,_=base.retained(setup,human=human)
    identity=repo.get_identity(scope.primary_identity_id)
    stop=AsyncMock();service.runtime=SimpleNamespace(supervisor_socket='/unused',controller_id='owner',browser_runtimes=SimpleNamespace(stop_identity=stop))
    monkeypatch.setattr(ChromeSupervisorClient,'_request',AsyncMock(return_value={'running':True,'cdp_ready':True,'instance_id':'chrome'}))
    probe=AsyncMock();monkeypatch.setattr(module,'_native_renderer_responsive',probe)
    service._schedule_native_drain(identity,probe_renderer=True);await service._native_drains[identity.identity_id]
    stop.assert_not_awaited();probe.assert_not_awaited()
    assert store.get_target(target.allocation_id).state=='LIVE'
    assert store.get_recovery(identity.identity_id).original_target_id==recovery.original_target_id

@pytest.mark.asyncio
@pytest.mark.parametrize('failure',[None,TimeoutError(),RuntimeError('target disappeared')])
async def test_renderer_probe_does_not_navigate_or_create_pages(monkeypatch,failure):
    from doxagent.site_strategy import runtime
    calls=[]
    class CDP:
        def __init__(self,url):pass
        async def start(self,**kw):assert kw=={'manage_popups':False}
        async def send(self,method,params=None,**kw):
            calls.append(method)
            if method=='Target.getTargets':return {'targetInfos':[{'type':'page','targetId':'existing','url':'https://www.investing.com/equities/intel-corp-news'}]}
            if method=='Target.attachToTarget':return {'sessionId':'s'}
            if method=='Runtime.evaluate' and failure:raise failure
            return {}
        async def detach_transport(self):calls.append('detach')
    monkeypatch.setattr(runtime,'_RawBrowserCDP',CDP)
    result=await module._native_renderer_responsive({'cdp_websocket_url':'ws://127.0.0.1/browser'})
    assert result is (not isinstance(failure,TimeoutError))
    assert calls==['Target.getTargets','Target.attachToTarget','Runtime.evaluate','detach']

@pytest.mark.asyncio
async def test_native_drain_wakes_on_actual_profile_business_release(setup,monkeypatch):
    repo,service,store,scope=setup;identity=repo.get_identity(scope.primary_identity_id)
    stop=AsyncMock(return_value=True)
    service.runtime=SimpleNamespace(supervisor_socket='/unused',controller_id='owner',browser_runtimes=SimpleNamespace(stop_identity=stop))
    monkeypatch.setattr(ChromeSupervisorClient,'_request',AsyncMock(return_value={'running':True,'cdp_ready':True,'instance_id':'frozen'}))
    entered=asyncio.Event()
    async def frozen(native):entered.set();return False
    monkeypatch.setattr(module,'_native_renderer_responsive',frozen)
    async with service.profile_use.business(identity.profile_id):
        service._schedule_native_drain(identity,probe_renderer=True)
        await entered.wait();await asyncio.sleep(.03)
        stop.assert_not_awaited()
    await asyncio.wait_for(service._native_drains[identity.identity_id],.5)
    stop.assert_awaited_once()

@pytest.mark.asyncio
async def test_ema_public_page_fetched_once_for_five_independent_ticker_bindings(tmp_path):
    import json
    from doxagent.message_bus_v2.biopharma_sources import initial_sources
    from tests.test_message_collection_plane import setup_plane
    repo,bus,worker,adapter,store=setup_plane(tmp_path)
    try:
        cfg=worker.config_loader();original=next(iter(cfg.bindings.values()));source=next(s for s in initial_sources()if s.source_id=='ema_chmp_highlights')
        source=source.model_copy(update={'scheduler_constraints':source.scheduler_constraints.model_copy(update={'minimum_request_gap_seconds':0})})
        cfg.sources={source.source_id:source};cfg.bindings={};cfg.seeds={}
        for ticker in ['BHVN','TARA','TGTX','IGC','OCS']:
            binding=original.model_copy(update={'source_id':source.source_id,'binding_id':ticker+':'+source.source_id,'ticker':ticker,'polling':original.polling.model_copy(update={'target_interval_seconds':20})})
            cfg.bindings[binding.binding_id]=binding
        await worker.refresh(seeds=True)
        assert len(worker.desired)==1
        desired=next(iter(worker.desired.values()));assert len(desired[1])==5
        await worker.acquire(*desired)
        assert adapter.calls==1
        capture=store.pending()[0]
        assert len(json.loads(capture['payload'])['targets'])==5
        assert len([r for r in store.head_rows()if r['required']==1])==5
        assert source.acquisition_mode.value=='by_ticker'
    finally:
        worker._configuration_reader.shutdown(wait=True);store.close();repo.close()

@pytest.mark.asyncio
async def test_ema_merge_retires_old_work_and_preserves_checkpoint_after_restart(tmp_path):
    import json
    from doxagent.message_bus_v2.biopharma_sources import initial_sources
    from doxagent.message_bus_v2.public_listing import endpoint_units
    from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
    from tests.test_message_collection_plane import setup_plane
    repo,bus,worker,adapter,store=setup_plane(tmp_path)
    try:
        cfg=worker.config_loader();old=next(iter(cfg.bindings.values()));source=next(s for s in initial_sources()if s.source_id=='ema_chmp_highlights');cfg.sources={source.source_id:source};cfg.bindings={};cfg.seeds={}
        for ticker in ['BHVN','TARA','TGTX','IGC','OCS']:
            b=old.model_copy(update={'source_id':source.source_id,'binding_id':ticker+':'+source.source_id,'ticker':ticker});cfg.bindings[b.binding_id]=b
            unit=next(iter(endpoint_units(source,b)))
            states={(b.binding_id,unit):{'required':1,'state':{'checkpoint':{'seen':{'saved':'version'}},'bootstrap_complete':True,'status':'failed'},'generation':'previous'}}
            store.configure_work(source,[b],unit,'previous',states,physical_key=(b.binding_id,unit))
        worker.states=store.states();await worker.refresh(seeds=True)
        assert len(worker.desired)==1
        reopened=AcquisitionStore(store.path)
        try:
            active=[v for v in reopened.states().values()if v['required']==1]
            assert len(active)==5
            assert all(v['state']['checkpoint']=={'seen':{'saved':'version'}}for v in active)
            with reopened.connect()as d:
                rows=d.execute('SELECT p.members_json FROM collector_work w JOIN collector_plan p USING(plan_id) WHERE w.source_id=?',(source.source_id,)).fetchall()
            assert sum(any(m['required']==1 for m in json.loads(r[0]).values())for r in rows)==1
        finally:reopened.close()
    finally:worker._configuration_reader.shutdown(wait=True);store.close();repo.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('parity',[0,1])
@pytest.mark.parametrize('status',[200,429])
async def test_google_fixed_query_affinity_uses_one_existing_client_and_preserves_retry(parity,status):
    import httpx
    from datetime import timedelta
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.news_adapters import GoogleNewsSearchRssAdapter
    from doxagent.message_bus_v2.schema import sha256_text,utc_now
    from tests.test_message_bus_market_sources import context
    query=next('issuer '+str(n)for n in range(20)if int(sha256_text('issuer '+str(n)+' when:1d')[:8],16)%2==parity)
    response=httpx.Response(status,text='<rss><channel></channel></rss>',headers={'Retry-After':'120'},request=httpx.Request('GET','https://news.google.com/rss/search'))
    primary=SimpleNamespace(get=AsyncMock(return_value=response));direct=SimpleNamespace(get=AsyncMock(return_value=response))
    adapter=GoogleNewsSearchRssAdapter(DoxAgentSettings(_env_file=None),primary,direct_client=direct)
    ctx=context('google_news_search_rss',query_plan={'queries':[{'query':query}],'language':'en','terms_revision':1});before=utc_now()
    first=await adapter.poll(ctx);second=await adapter.poll(ctx)
    selected=direct if parity else primary;unused=primary if parity else direct
    assert selected.get.await_count==2;unused.get.assert_not_awaited()
    assert first.acquisition_metadata['google_routing_lane']==second.acquisition_metadata['google_routing_lane']
    assert selected.get.await_args_list[0]==selected.get.await_args_list[1]
    if status==429:
        assert first.failures[0].error_code=='HTTP_RATE_LIMIT'
        assert first.site_access_retry_not_before>=before+timedelta(seconds=120)
        assert not first.window_done
    else:assert not first.failures

def test_ibkr_failed_socket_does_not_start_reader_or_wait_for_callback(monkeypatch):
    import sys
    from types import ModuleType
    from doxagent.message_bus_v2.ibkr_news import IbkrNewsGateway
    from doxagent.settings import DoxAgentSettings
    calls=[]
    class Wrapper:pass
    class Client:
        def __init__(self,wrapper):pass
        def connect(self,*a,**kw):calls.append('connect')
        def isConnected(self):return False
        def disconnect(self):calls.append('disconnect')
        def run(self):pytest.fail('disconnected socket started reader')
    client=ModuleType('ibapi.client');client.EClient=Client
    wrapper=ModuleType('ibapi.wrapper');wrapper.EWrapper=Wrapper
    monkeypatch.setitem(sys.modules,'ibapi.client',client);monkeypatch.setitem(sys.modules,'ibapi.wrapper',wrapper)
    gateway=IbkrNewsGateway(DoxAgentSettings(_env_file=None,IBKR_TWS_ENABLED=True))
    with pytest.raises(ConnectionError,match='news socket not connected'):gateway._ensure()
    assert calls==['connect','disconnect'] and gateway._app is None and gateway._thread is None
