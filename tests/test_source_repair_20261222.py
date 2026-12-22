import asyncio,json
from unittest.mock import AsyncMock
from types import SimpleNamespace
import pytest
from tests.test_browser_recovery import setup
from doxagent.site_strategy import service as module
from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient
from doxagent.site_strategy.service import ProfileUnavailableError

@pytest.mark.asyncio
async def test_frozen_native_drain_fences_new_browser_users_until_old_user_releases(setup,monkeypatch):
 repo,service,store,scope=setup;identity=repo.get_identity(scope.primary_identity_id)
 stop=AsyncMock(return_value=True);service.runtime=SimpleNamespace(supervisor_socket='/unused',controller_id='owner',browser_runtimes=SimpleNamespace(stop_identity=stop))
 monkeypatch.setattr(ChromeSupervisorClient,'_request',AsyncMock(return_value={'running':True,'cdp_ready':True,'instance_id':'same-native'}))
 monkeypatch.setattr(module,'_native_renderer_responsive',AsyncMock(return_value=False))
 async with service.profile_use.business(identity.profile_id):
  service._schedule_native_drain(identity,probe_renderer=True)
  for _ in range(100):
   if identity.profile_id in service.profile_use._exclusive:break
   await asyncio.sleep(.01)
  assert identity.profile_id in service.profile_use._exclusive
  with pytest.raises(ProfileUnavailableError,match='profile_control_in_progress'):
   async with service.profile_use.business(identity.profile_id):pytest.fail('new user entered drain')
  stop.assert_not_awaited()
 await asyncio.wait_for(service._native_drains[identity.identity_id],1)
 stop.assert_awaited_once_with(identity,reason='unhealthy_native_graceful_recovery',expected_instance_id='same-native')
 assert not service.profile_use._exclusive and not service.profile_use._active

@pytest.mark.asyncio
@pytest.mark.parametrize('url,expected',[('about:blank',False),('chrome://extensions/',True)])
async def test_native_probe_checks_initial_blank_but_never_browser_ui(monkeypatch,url,expected):
 from doxagent.site_strategy import runtime
 calls=[]
 class Raw:
  def __init__(self,url):pass
  async def start(self,**kw):assert kw=={'manage_popups':False}
  async def send(self,method,params=None,**kw):
   calls.append(method)
   if method=='Target.getTargets':return {'targetInfos':[{'type':'page','targetId':'initial','url':url}]}
   if method=='Target.attachToTarget':return {'sessionId':'s'}
   if method=='Runtime.evaluate':raise TimeoutError()
   return {}
  async def detach_transport(self):pass
 monkeypatch.setattr(runtime,'_RawBrowserCDP',Raw)
 assert await module._native_renderer_responsive({'cdp_websocket_url':'ws://local'})is expected
 assert ('Runtime.evaluate'in calls)==(url=='about:blank')

def test_aurora_malformed_index_row_does_not_abort_valid_cms_articles():
 from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
 from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing,listing_fingerprint
 spec=next(s for s in initial_endpoints()if s.endpoint_id=='aur.newsroom')
 row={'sys':{'revision':3,'id':'same-id','contentType':{'sys':{'id':'newsPage'}}},'fields':{'title':{'en-US':'Aurora Announces New Trucking Program'},'slug':{'en-US':'new-program'},'publishedAt':{'en-US':'2026-12-22T10:00:00Z'}}}
 bad={'sys':{'id':'invalid-test-entry','contentType':{'sys':{'id':'newsPage'}}},'fields':{'title':{'en-US':'Invalid markup test entry'},'slug':{'en-US':'missing-page'}}}
 messages=parse_listing(spec,json.dumps({'hits':[bad,row]}))[0];assert len(messages)==1;first=messages[0]
 assert first.raw_payload['guid']=='same-id' and first.raw_payload['provider_version']=='3'
 with pytest.raises(ValueError,match='empty_or_changed'):parse_listing(spec,json.dumps({'hits':[bad]}))
 row['fields']['title']['en-US']='Aurora Announces Updated Trucking Program';second=parse_listing(spec,json.dumps({'hits':[row]}))[0][0]
 assert first.url==second.url and listing_fingerprint(first)!=listing_fingerprint(second)
 row['sys']['revision']=4;assert parse_listing(spec,json.dumps({'hits':[row]}))[0][0].raw_payload['provider_version']=='4'

def test_asts_custom_allows_exact_official_ir_host_and_still_rejects_other_hosts():
 from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
 from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing,IrContractError
 spec=next(s for s in initial_endpoints()if s.endpoint_id=='asts.custom')
 row={'topic':'ASTS','permalink':'https://investors.ast-science.com/press-releases/company-update','headline':'AST SpaceMobile Announces Company Update','datetime':1797933600,'newsid':''}
 assert len(parse_listing(spec,json.dumps([row]))[0])==1
 row['permalink']='https://investors.ast-science.com.example.org/press-releases/company-update'
 with pytest.raises(IrContractError):parse_listing(spec,json.dumps([row]))


def test_ir_control_patch_is_idempotent_and_preserves_every_other_endpoint(tmp_path):
 from tests.fixtures.message_bus_v2 import _bus
 from scripts.ops.configure_ir_host_repair_20261222 import apply
 from doxagent.message_bus_v2.schema import UpdateActor
 repo,bus=_bus(tmp_path/'bus.db');source=bus.require_source('corporate_ir_press_releases')
 entries=[dict(v)for v in source.default_parameters['endpoints']]
 row=next(v for v in entries if v['endpoint_id']=='asts.custom');row['allowed_article_hosts']=[v for v in row['allowed_article_hosts']if v!='investors.ast-science.com']
 params={**source.default_parameters,'endpoints':entries,'endpoint_intervals':{'asts.custom':7,'aur.newsroom':8}}
 before=bus.update_source(source.source_id,{'default_parameters':params},actor=UpdateActor.USER)
 try:
  assert apply(bus)['changed'];after=bus.require_source(source.source_id)
  assert after.default_parameters['endpoint_intervals']==params['endpoint_intervals']
  assert [v for v in after.default_parameters['endpoints']if v['endpoint_id']!='asts.custom']==[v for v in entries if v['endpoint_id']!='asts.custom']
  assert apply(bus)=={'changed':False,'version':after.version}
 finally:repo.close()

from tests.test_investing_cold_standby import pool
@pytest.mark.asyncio
async def test_manual_cold_slot_can_drain_a_browser_past_old_five_second_bound(pool):
 from doxagent.site_strategy.maintenance import MaintenanceController
 repo,service,_,scope,ids,live,order=pool
 async with service.profile_use.business(ids[1],browser=True):
  task=asyncio.create_task(MaintenanceController(service)._prepare_cold_maintenance(scope,ids[2]))
  await asyncio.sleep(5.1)
  assert not task.done() and not order
 await asyncio.wait_for(task,1)
 assert order==[('stop',ids[1]),('start',ids[2])]and len(live)==2

@pytest.mark.asyncio
async def test_automatic_cold_switch_rechecks_challenge_created_after_selection(pool,monkeypatch):
 from contextlib import asynccontextmanager
 from tests.test_investing_cold_standby import limited
 from doxagent.site_strategy import investing_standby
 from doxagent.site_strategy.governance_repository import GovernanceRepository
 from doxagent.site_strategy.governance_models import scope_active_identity_ids
 repo,service,store,scope,ids,live,order=pool;await limited(pool,ids[0])
 original=GovernanceRepository.current_challenge;late={'challenge':False};control=service.profile_use.control
 def challenge(self,identity):
  if late['challenge']and identity==ids[0]:return SimpleNamespace(state='OPEN')
  return original(self,identity)
 monkeypatch.setattr(GovernanceRepository,'current_challenge',challenge)
 @asynccontextmanager
 async def interleave(profile,identity,**kw):
  async with control(profile,identity,**kw)as value:
   late['challenge']=True
   yield value
 monkeypatch.setattr(service.profile_use,'control',interleave)
 result=await investing_standby._replace(service,scope)
 assert result['reason']=='profile_retained'and not order and live==set(ids[:2])
 assert scope_active_identity_ids(scope,repo.get_runtime('scope:'+scope.scope_id))==ids[:2]

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['BROWSER','BROWSER_FETCH'])
@pytest.mark.parametrize('site,probe',[('yahoo_finance',True),('investing',True),('reuters',False),('bloomberg',False)])
async def test_parent_browser_deadline_still_reaches_independent_renderer_proof(setup,monkeypatch,site,probe,mode):
 from unittest.mock import Mock
 from doxagent.site_strategy.schema import AccessCombination,AccessRequest
 repo,service,store,scope=setup;identity=repo.get_identity(scope.primary_identity_id)
 from doxagent.site_strategy.schema import BrowserRuntimeKind
 repo.apply_identity(identity.model_copy(update={'runtime_kind':BrowserRuntimeKind.EXTERNAL_CHROME}),expected_revision=identity.revision,actor='test')
 identity=repo.get_identity(identity.identity_id)
 request=AccessRequest(operation_id='parent-deadline',url='https://www.investing.com/equities/intel-corp-news',purpose='CRAWLER',mode=mode,execution_budget_ms=1)
 resolved=service.resolve(request.url).model_copy(update={'site_id':site,'match_evidence':{}})
 combination=AccessCombination(id=identity.identity_id,identity_id=identity.identity_id)
 async def timeout(*args):await asyncio.sleep(.025);raise TimeoutError()
 service.runtime=SimpleNamespace(execute=AsyncMock(side_effect=timeout));schedule=Mock();monkeypatch.setattr(service,'_schedule_native_drain',schedule)
 await service._attempt(request,resolved,combination,repo.get_profile(identity.profile_id),repo.get_egress(identity.egress_id))
 service.runtime.execute.assert_awaited_once()
 if probe:schedule.assert_called_once_with(identity,probe_renderer=True)
 else:schedule.assert_not_called()

@pytest.mark.asyncio
@pytest.mark.parametrize('site,probe',[('investorshub',True),('bloomberg',False)])
async def test_evidenced_investorshub_attach_failure_uses_existing_native_proof(setup,monkeypatch,site,probe):
 from unittest.mock import Mock
 from doxagent.site_strategy.schema import AccessCombination,AccessRequest,BrowserRuntimeKind
 from doxagent.site_strategy.worker_manager import IdentityOperationError
 repo,service,store,scope=setup;identity=repo.get_identity(scope.primary_identity_id)
 repo.apply_identity(identity.model_copy(update={'runtime_kind':BrowserRuntimeKind.EXTERNAL_CHROME}),expected_revision=identity.revision,actor='test');identity=repo.get_identity(identity.identity_id)
 request=AccessRequest(operation_id='typed-attach',url='https://www.investing.com/equities/intel-corp-news',purpose='CRAWLER',mode='BROWSER')
 resolved=service.resolve(request.url).model_copy(update={'site_id':site,'match_evidence':{}});combination=AccessCombination(id=identity.identity_id,identity_id=identity.identity_id)
 exc=IdentityOperationError('RUNTIME_UNAVAILABLE','browser_cdp_attach_failed');exc.controller_recycled=True
 service.runtime=SimpleNamespace(execute=AsyncMock(side_effect=exc));schedule=Mock();monkeypatch.setattr(service,'_schedule_native_drain',schedule)
 await service._attempt(request,resolved,combination,repo.get_profile(identity.profile_id),repo.get_egress(identity.egress_id))
 service.runtime.execute.assert_awaited_once()
 if probe:schedule.assert_called_once_with(identity,probe_renderer=True)
 else:schedule.assert_not_called()

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['BROWSER','BROWSER_FETCH'])
@pytest.mark.parametrize('site,probe',[('yahoo_finance',True),('investing',True),('reuters',False),('bloomberg',False)])
async def test_outer_access_deadline_corroborates_native_without_marking_site_health(setup,monkeypatch,site,probe,mode):
 from unittest.mock import Mock
 from doxagent.site_strategy.schema import AccessCombination,AccessRequest,BrowserRuntimeKind
 repo,service,store,scope=setup;identity=repo.get_identity(scope.primary_identity_id)
 repo.apply_identity(identity.model_copy(update={'runtime_kind':BrowserRuntimeKind.EXTERNAL_CHROME}),expected_revision=identity.revision,actor='test');identity=repo.get_identity(identity.identity_id)
 request=AccessRequest(operation_id='outer-deadline',url='https://www.investing.com/equities/intel-corp-news',purpose='CRAWLER',mode=mode,remaining_budget_ms=20)
 resolved=service.resolve(request.url).model_copy(update={'site_id':site});resolved=resolved.model_copy(update={'access':resolved.access.model_copy(update={'combinations':[AccessCombination(id=identity.identity_id,identity_id=identity.identity_id)]})})
 monkeypatch.setattr(service,'_resolve_request',lambda request:resolved)
 async def blocked(*a,**kw):await asyncio.sleep(1)
 monkeypatch.setattr(service,'_execute_uncached',blocked);schedule=Mock();monkeypatch.setattr(service,'_schedule_native_drain',schedule)
 async def entry(request):return await service._execute_deadlined(request)
 monkeypatch.setattr(service,'_execute_entry',entry)
 result=await service.execute(request)
 assert result.reason_code=='access_budget_exhausted' and not service._scope_inflight
 if probe:schedule.assert_called_once_with(identity,probe_renderer=True)
 else:schedule.assert_not_called()

@pytest.mark.asyncio
async def test_recovery_without_an_original_page_does_not_pin_a_frozen_native(setup,monkeypatch):
 from doxagent.site_strategy.governance_repository import GovernanceRepository
 repo,service,store,scope=setup;identity=repo.get_identity(scope.primary_identity_id)
 monkeypatch.setattr(GovernanceRepository,'get_recovery',lambda *args:SimpleNamespace(phase='BACKOFF',original_target_id=None))
 stop=AsyncMock(return_value=True);service.runtime=SimpleNamespace(supervisor_socket='/unused',controller_id='owner',browser_runtimes=SimpleNamespace(stop_identity=stop))
 monkeypatch.setattr(ChromeSupervisorClient,'_request',AsyncMock(return_value={'running':True,'cdp_ready':True,'instance_id':'frozen'}));monkeypatch.setattr(module,'_native_renderer_responsive',AsyncMock(return_value=False))
 service._schedule_native_drain(identity,probe_renderer=True);await service._native_drains[identity.identity_id];stop.assert_awaited_once()

@pytest.mark.asyncio
@pytest.mark.parametrize('mode',['BROWSER','BROWSER_FETCH'])
async def test_real_yahoo_scope_public_execute_deadline_reaches_both_external_identities(setup,monkeypatch,mode):
 from unittest.mock import Mock
 from doxagent.site_strategy.schema import AccessRequest,BrowserRuntimeKind
 repo,service,store,_=setup;scope=store.get_scope('source:yahoo_finance_news');assert scope
 for identity_id in [scope.primary_identity_id,scope.fallback_identity_id]:
  identity=repo.get_identity(identity_id);repo.apply_identity(identity.model_copy(update={'runtime_kind':BrowserRuntimeKind.EXTERNAL_CHROME}),expected_revision=identity.revision,actor='test')
 request=AccessRequest(operation_id='real-yahoo-deadline',origin_scope_id=scope.scope_id,url='https://finance.yahoo.com/quote/SNOW/latest-news/',purpose='CRAWLER',mode=mode,remaining_budget_ms=150)
 async def blocked(*args):await asyncio.sleep(2)
 service.runtime.execute=AsyncMock(side_effect=blocked);schedule=Mock();monkeypatch.setattr(service,'_schedule_native_drain',schedule)
 result=await service.execute(request)
 if service._inflight:await asyncio.wait_for(asyncio.gather(*list(service._inflight.values()),return_exceptions=True),1)
 assert result.reason_code=='access_budget_exhausted'
 assert {call.args[0].identity_id for call in schedule.call_args_list}=={scope.primary_identity_id,scope.fallback_identity_id}
 assert all(call.kwargs=={'probe_renderer':True}for call in schedule.call_args_list)
