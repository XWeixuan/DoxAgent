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
