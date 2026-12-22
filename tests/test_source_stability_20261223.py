import asyncio
from datetime import datetime, UTC, timedelta
from types import SimpleNamespace
import httpx
import pytest
from doxagent.message_bus_v2.benzinga_batch import common_branch_frontiers
from doxagent.message_bus_v2.adapters import BenzingaNewsAdapter
from doxagent.settings import DoxAgentSettings
from tests.test_message_bus_v2_news_sources import _context

@pytest.mark.asyncio
@pytest.mark.parametrize('status',[401,403,429,503])
async def test_benzinga_http_classification_and_retry(tmp_path,status):
 context,repo=_context(tmp_path,'benzinga_news',{})
 adapter=BenzingaNewsAdapter(DoxAgentSettings(_env_file=None,benzinga_api_key='test'),None)
 async def fail(*a,**kw):
  r=httpx.Response(status,headers={'Retry-After':'120'},request=httpx.Request('GET','https://api.benzinga.com/api/v2/news'))
  r.raise_for_status()
 adapter._json=fail
 try:
  before=datetime.now(UTC);result=await adapter.poll(context)
  assert len(result.failures)==2 and not result.window_done
  assert result.site_access_retry_not_before>=before+timedelta(seconds=119)
  assert all(f.error_code==('HTTP_RATE_LIMIT'if status==429 else 'BENZINGA_HTTP_'+str(status))for f in result.failures)
  assert not result.next_checkpoint['branches']
 finally:repo.close()

def test_frontier_requires_every_member_and_replays_unfinished_branch():
 states=[{'bootstrap_complete':True,'checkpoint':{'branches':{'tickers':{'since':'2026-12-22T10:00:00+00:00','page':4},'topics':{'since':'2026-12-22T11:00:00+00:00'}}}},
 {'bootstrap_complete':True,'checkpoint':{'branches':{'tickers':{'since':'2026-12-22T09:00:00+00:00'},'topics':{'since':'2026-12-22T12:00:00+00:00'}}}}]
 assert common_branch_frontiers(states)=={'tickers':'2026-12-22T09:00:00+00:00','topics':'2026-12-22T11:00:00+00:00'}
 states[1]['bootstrap_complete']=False
 assert common_branch_frontiers(states)=={}

@pytest.mark.asyncio
async def test_rebuilt_batch_uses_common_frontier_not_thirty_days(tmp_path):
 context,repo=_context(tmp_path,'benzinga_news',{});start=context.requested_at-timedelta(seconds=60)
 context=context.model_copy(update={'query_plan':{'benzinga_tickers':['MU','SNOW'],'benzinga_branch_since':{'tickers':start.isoformat(),'topics':start.isoformat()}}})
 adapter=BenzingaNewsAdapter(DoxAgentSettings(_env_file=None,benzinga_api_key='test'),None);calls=[]
 async def get(ctx,url,params,**kw):calls.append(params);return []
 adapter._json=get
 try:
  result=await adapter.poll(context)
  assert result.window_done and not result.failures
  assert all(c['page']==0 and c['updatedSince']==int(start.timestamp())for c in calls)
 finally:repo.close()


def test_ft_editorial_package_families_keep_unknown_aliases_visible():
 from urllib.parse import urlsplit
 from doxagent.message_bus_v2.premium_publishers import ft_non_article_kind
 assert ft_non_article_kind(urlsplit('https://www.ft.com/year-in-a-word-2026?syndication=1'))=='editorial_package'
 assert ft_non_article_kind(urlsplit('https://www.ft.com/year-in-a-word-2027'))=='editorial_package'
 assert ft_non_article_kind(urlsplit('https://www.ft.com/new-valid-article-alias'))is None
 assert ft_non_article_kind(urlsplit('https://evil.com/year-in-a-word-2026'))is None


def test_three_active_pool_requires_explicit_opt_in_and_retains_one_cold():
 from doxagent.site_strategy.governance_models import SourceAccessScope,scope_active_identity_ids
 from doxagent.site_strategy.schema import SiteRuntimeState,CombinationRuntime
 scope=SourceAccessScope(scope_id='source:investing_ticker_news',source_id='investing_ticker_news',owner_site_id='investing',primary_identity_id='main',fallback_identity_id='backup',verification_plan={'crawler_routing':'active_pool','active_identity_count':3,'additional_active_identity_ids':['cold-2'],'cold_standby_identity_ids':['cold-1']})
 state=SiteRuntimeState(runtime_key='scope:'+scope.scope_id,combinations={'main':CombinationRuntime(capabilities={'POOL_ROUTING':{'active_identity_ids':['main','backup','cold-2']}})})
 assert scope_active_identity_ids(scope,state)==['main','backup','cold-2']
 with pytest.raises(ValueError):scope_active_identity_ids(scope,state.model_copy(update={'combinations':{'main':CombinationRuntime(capabilities={'POOL_ROUTING':{'active_identity_ids':['main','backup']}})}}))


from tests.test_browser_recovery import setup
from unittest.mock import AsyncMock

@pytest.mark.asyncio
@pytest.mark.parametrize('diagnostic_failure',[False,True])
async def test_public_deadline_diagnostic_keeps_budget_result(setup,monkeypatch,diagnostic_failure):
 from doxagent.site_strategy.schema import AccessRequest
 repo,service,store,scope=setup
 async def blocked(*a):await asyncio.sleep(1)
 monkeypatch.setattr(service,'_execute_entry',blocked)
 monkeypatch.setattr(service,'_corroborate_browser_timeout',AsyncMock())
 emit=AsyncMock(side_effect=RuntimeError('diagnostic queue unavailable')if diagnostic_failure else None)
 monkeypatch.setattr(service,'_append_diagnostic',emit)
 result=await service.execute(AccessRequest(operation_id='terminal-budget',url='https://www.investing.com/equities/intel-corp-news',origin_scope_id=scope.scope_id,purpose='CRAWLER',mode='BROWSER',remaining_budget_ms=20))
 assert result.reason_code=='access_budget_exhausted' and result.site_id=='investing'
 emit.assert_awaited_once();event=emit.call_args.args[0]
 assert event.category=='ACCESS_RESULT' and event.site_id=='investing' and event.payload['boundary']=='public_execute'


@pytest.mark.parametrize('legacy',[False,True])
def test_reuters_ramp_never_exceeds_old_load_and_finishes_smoothly(monkeypatch,legacy):
 from contextlib import nullcontext
 from doxagent.site_strategy import service as module
 now=datetime.now(UTC);state=SimpleNamespace(probation_until=now,recovered_at=now-timedelta(seconds=300),natural_success_at=now,capability_windows={})
 state.probation_interval_ms=10000
 repo=SimpleNamespace(read_scope=nullcontext,get_identity_runtime=lambda k:state,get_identity=lambda k:SimpleNamespace(owner_scope_id=None if legacy else 'source:reuters_site_search',profile_id=k),get_profile=lambda k:SimpleNamespace(site_id='reuters'))
 service=SimpleNamespace(repository=repo);intervals=[]
 for second in range(0,362):
  monkeypatch.setattr(module,'utc_now',lambda second=second:now+timedelta(seconds=second))
  value=module.SiteStrategyService._identity_navigation_interval(service,'reuters-active-3',1500)
  old=max(1500,round(10000-8500*second/300))
  assert value>=old
  intervals.append(value)
 assert intervals[0]==10000 and intervals[-1]==1500
 assert intervals[300]>1500 and abs(intervals[360]-intervals[359])<=2


@pytest.mark.asyncio
async def test_ft_login_body_challenge_retains_new_target_and_reports_task(setup,monkeypatch):
 from doxagent.site_strategy.governance_models import OwnedBrowserTarget,MaintenanceSession,BrowserRecovery
 from doxagent.site_strategy.runtime import RuntimeResponse
 from doxagent.site_strategy.governance_repository import GovernanceRepository
 from doxagent.site_strategy.recovery import recovery_context
 repo,service,store,original_scope=setup
 scope=original_scope.model_copy(update={'scope_id':'publisher:ft','source_id':None,'owner_site_id':'ft','verification_plan':{}})
 identity=repo.get_identity(scope.primary_identity_id)
 old_scope=GovernanceRepository.maintenance_scope
 monkeypatch.setattr(GovernanceRepository,'maintenance_scope',lambda self,k:scope if k==scope.scope_id else old_scope(self,k))
 original_strategy=repo.get_strategy;spec=original_strategy('investing').model_copy(update={'site_id':'ft'})
 monkeypatch.setattr(repo,'get_strategy',lambda k,*a,**kw:spec if k=='ft' else original_strategy(k,*a,**kw))
 monkeypatch.setattr(service,'resolve',lambda *a,**kw:SimpleNamespace(site_id='ft',body=spec.body))
 if identity.execution_mode!='identity':
  identity=repo.apply_identity(identity.model_copy(update={'execution_mode':'identity'}),expected_revision=identity.revision,actor='test')
 token=await service.profile_use.begin_maintenance(identity.profile_id,session_id='ft-login')
 original=store.save_target(OwnedBrowserTarget(identity_id=identity.identity_id,browser_instance_id='ft-chrome',worker_epoch=1,target_id='home',state='LIVE'))
 session=store.save_session(MaintenanceSession(kind='LOGIN',scope_id=scope.scope_id,site_id='ft',identity_id=identity.identity_id,control_token=token,allocation_id=original.allocation_id,target_id='home',browser_instance_id='ft-chrome'))
 service.runtime.inspect_challenge=AsyncMock(return_value=RuntimeResponse(200,'https://www.ft.com/',{},'<html><title>Financial Times</title><body>Home</body></html>'))
 url='https://www.ft.com/content/2268b715-b715-41a8-9d78-bce3e77811af'
 async def probe(request,member,egress):
  assert request.recipe_parameters['_retain_recovery_probe'] and request.origin_scope_id==scope.scope_id
  target=store.save_target(OwnedBrowserTarget(identity_id=member.identity_id,browser_instance_id='ft-chrome',worker_epoch=1,target_id='article-challenge',state='LIVE'))
  recovery=store.begin_recovery(BrowserRecovery(identity_id=member.identity_id,scope_id=scope.scope_id,site_id='ft',original_allocation_id=target.allocation_id,original_target_id=target.target_id,original_instance_id='ft-chrome',original_url=url,handling_mode='HUMAN',assessment={'kind':'INTERACTIVE','handling_mode':'HUMAN'},affected_contexts=[recovery_context(request)]).model_dump())
  return RuntimeResponse(403,url,{},'<html>Challenge</html>',challenge_token=recovery.challenge_task_id,assessment={'kind':'INTERACTIVE','handling_mode':'HUMAN'})
 service.runtime.probe_recovery=AsyncMock(side_effect=probe)
 report=await service.verify_scope_session(session,article_url=url)
 task=store.current_challenge(identity.identity_id)
 assert report.challenge=='BLOCKED' and report.challenge_task_id==task.task_id
 assert task.original_target_id=='article-challenge' and task.purpose=='BODY'
 assert store.get_target(original.allocation_id).state=='LIVE'
 assert store.get_session(session.session_id).state=='OPEN'


from tests.test_investing_cold_standby import pool,limited

@pytest.mark.asyncio
async def test_three_active_switch_keeps_three_instances_and_shared_clock(pool):
 from doxagent.site_strategy import investing_standby
 from doxagent.site_strategy.governance_models import scope_active_identity_ids
 repo,service,store,old,ids,live,order=pool
 scope=store.apply_scope(old.model_copy(update={'verification_plan':{**old.verification_plan,'active_identity_count':3,'additional_active_identity_ids':[ids[2]],'cold_standby_identity_ids':[ids[3]]}}),old.revision)
 live.add(ids[2])
 async def warm(identity,egress):
  order.append(('start',identity.identity_id));live.add(identity.identity_id);assert len(live)<=3
 service.runtime.browser_runtimes.prewarm=AsyncMock(side_effect=warm)
 await limited(pool,ids[0]);key='scope:'+scope.scope_id
 service.budgets.joint._site_next[key]=12345
 await investing_standby.schedule(service,scope)
 assert live==set(ids[1:]) and order==[('stop',ids[0]),('start',ids[3])]
 assert scope_active_identity_ids(scope,repo.get_runtime(key))==[ids[3],ids[1],ids[2]]
 assert service.budgets.joint._site_next[key]==12345
 counts={i:0 for i in live}
 for _ in range(15):
  async with service.budgets.joint.route_members(key,[(i,2,500)for i in sorted(live)])as member:counts[member]+=1
 assert set(counts.values())=={5}
