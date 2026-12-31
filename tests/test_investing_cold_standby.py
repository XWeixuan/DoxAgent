"""Simulated real 429/Chrome lifecycle; no publisher traffic or live mutations."""
import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.site_strategy import investing_standby
from doxagent.site_strategy.governance_models import (
    MaintenanceSession, SourceAccessScope, scope_active_identity_ids, scope_identity_ids,
)
from doxagent.site_strategy.runtime import RuntimeResponse
from doxagent.site_strategy.schema import AccessMode, AccessRequest, FailureCategory, SitePurpose, utc_now
from doxagent.site_strategy.worker_manager import IdentityOperationError, IdentityWorkerManager
from tests.test_browser_recovery import setup as base_setup


@pytest.fixture
def pool(tmp_path):
    generator = base_setup.__wrapped__(tmp_path)
    repo, service, store, original = next(generator)
    first = repo.get_identity(original.primary_identity_id)
    profile = repo.get_profile(first.profile_id)
    egress = repo.get_egress(first.egress_id)
    ids = [first.identity_id, 'investing-test-b', 'investing-test-c', 'investing-test-d']
    for n, identity_id in enumerate(ids):
        route = egress.model_copy(update={'egress_id':egress.egress_id if n==0 else f'cold-egress-{n}', 'observed_ip':f'203.0.113.{n+1}', 'status':'READY'})
        repo.upsert_egress(route)
        p = profile.model_copy(update={'profile_id':identity_id, 'directory_key':identity_id,
                                      'bound_egress_id':route.egress_id})
        repo.save_profile(p)
        spec = first.model_copy(update={'identity_id':identity_id,'profile_id':p.profile_id,
            'egress_id':route.egress_id,'owner_scope_id':original.scope_id,'enabled':True,
            'access':first.access.model_copy(update={'max_concurrency':2,'min_interval_ms':500})})
        repo.apply_identity(spec,expected_revision=first.revision if n==0 else None,actor='test')
    scope = store.apply_scope(original.model_copy(update={'fallback_identity_id':ids[1],
        'verification_plan':{**original.verification_plan,'crawler_routing':'active_pool',
            'cold_standby_identity_ids':ids[2:],'max_parallel_concurrency':4,'min_parallel_interval_ms':500}}),original.revision)
    live = set(ids[:2]); order = []

    async def stop(identity, **kw):
        order.append(('stop',identity.identity_id));live.discard(identity.identity_id);return True

    async def warm(identity, egress):
        order.append(('start',identity.identity_id));live.add(identity.identity_id);assert len(live)<=2

    service.runtime.browser_runtimes = SimpleNamespace(stop_identity=AsyncMock(side_effect=stop),prewarm=AsyncMock(side_effect=warm))
    yield repo, service, store, scope, ids, live, order
    next(generator, None)


async def limited(pool, member, retry=1):
    repo, service, _, scope, *_ = pool
    state = repo.get_runtime('scope:'+scope.scope_id)
    return await service.health.mark_failure(state.runtime_key,member,FailureCategory.ACCESS_RATE_LIMIT,
        'http_429',assigned_generation=state.generation,retry_after_seconds=retry,transport=AccessMode.BROWSER)


@pytest.mark.asyncio
async def test_switch_closes_old_before_start_and_preserves_cooldown_and_config(pool):
    repo, service, store, scope, ids, live, order = pool
    before = await limited(pool,ids[0],retry=1800)
    deadline = before.combinations[ids[0]].cooldown_until
    task = investing_standby.schedule(service,scope)
    assert investing_standby.schedule(service,scope) is task
    await task
    state = repo.get_runtime(before.runtime_key)
    assert scope_active_identity_ids(scope,state)==[ids[2],ids[1]]
    assert state.combinations[ids[0]].cooldown_until==deadline
    assert order==[('stop',ids[0]),('start',ids[2])]
    assert live=={ids[1],ids[2]}
    assert store.get_scope(scope.scope_id).revision==scope.revision
    # Durable ordinary URL resolution includes exactly the active pair.
    request = AccessRequest(operation_id='next',url='https://www.investing.com/equities/intel-corp-news',
        purpose='CRAWLER',mode='BROWSER',origin_scope_id=scope.scope_id,recipe_parameters={'ticker':'INTC'})
    resolved=service._resolve_request(request)
    assert {c.identity_id for c in resolved.access.combinations}==live
    assert len(scope_identity_ids(scope))==4
    assert state.combinations.get(ids[2]) is None  # No manufactured success/capability.


@pytest.mark.asyncio
async def test_both_limited_members_replace_without_third_instance(pool):
    _, service, _, scope, ids, live, order=pool
    await limited(pool,ids[0]);await limited(pool,ids[1])
    await investing_standby.schedule(service,scope)
    assert live==set(ids[2:])
    assert order==[('stop',ids[0]),('start',ids[2]),('stop',ids[1]),('start',ids[3])]


@pytest.mark.asyncio
@pytest.mark.parametrize('blocked',['stop_failed','human','same_ip','no_spare','not_429'])
async def test_no_unsafe_start_or_rotation_for_unproven_failure(pool,blocked):
    repo, service, store, scope, ids, live, order=pool
    state=await limited(pool,ids[0])
    if blocked=='stop_failed':service.runtime.browser_runtimes.stop_identity=AsyncMock(return_value=False)
    elif blocked=='human':store.save_session(MaintenanceSession(kind='LOGIN',scope_id=scope.scope_id,identity_id=ids[0],site_id='investing'))
    elif blocked=='same_ip':
        for i in ids[2:]:
            spec=repo.get_identity(i);egress=repo.get_egress(spec.egress_id)
            repo.upsert_egress(egress.model_copy(update={'observed_ip':'203.0.113.2'}))
    elif blocked=='no_spare':
        for i in ids[2:]:await limited(pool,i)
    else:
        state.combinations[ids[0]].last_failure='site_queue_timeout'
        repo.save_runtime(state,expected_generation=state.generation)
    task=investing_standby.schedule(service,scope)
    if task:await task
    assert live==set(ids[:2])
    service.runtime.browser_runtimes.prewarm.assert_not_awaited()
    assert not service._switching_scopes


@pytest.mark.asyncio
async def test_inflight_drain_defers_new_chrome_and_keeps_shared_budget(pool):
    repo, service, _, scope, ids, live, order=pool
    await limited(pool,ids[0]);key='scope:'+scope.scope_id
    service._scope_inflight[key]=1
    service.budgets.joint._site_next[key]=12345
    task=investing_standby.schedule(service,scope)
    await asyncio.sleep(.06)
    assert key in service._switching_scopes and not order
    service._scope_inflight.pop(key)
    await task
    assert service.budgets.joint._site_next[key]==12345
    assert repo.get_identity(ids[2]).access.max_concurrency==2
    assert repo.get_identity(ids[2]).access.min_interval_ms==500
    assert scope.verification_plan['max_parallel_concurrency']==4
    assert scope.verification_plan['min_parallel_interval_ms']==500


@pytest.mark.asyncio
async def test_cold_profile_commands_cannot_start_a_third_chrome(pool):
    repo, _, _, _, ids, _, _=pool
    workers=IdentityWorkerManager(repo,{})
    cold=repo.get_identity(ids[2])
    with pytest.raises(IdentityOperationError,match='cold_standby_requires_active_slot'):
        await workers.ensure(cold,repo.get_egress(cold.egress_id))
    assert not workers.workers


@pytest.mark.asyncio
async def test_due_identity_reenters_only_when_an_active_slot_needs_replacement(pool):
    repo, service, _, scope, ids, live, order=pool
    await limited(pool,ids[0]);await investing_standby.schedule(service,scope)
    state=repo.get_runtime('scope:'+scope.scope_id)
    state.combinations[ids[0]].cooldown_until=utc_now()-timedelta(seconds=1)
    repo.save_runtime(state,expected_generation=state.generation)
    assert investing_standby.schedule(service,scope) is None  # No healthy eviction or periodic third Chrome.
    await limited(pool,ids[2]);await investing_standby.schedule(service,scope)
    assert live==set(ids[:2])
    assert order[-2:]==[('stop',ids[2]),('start',ids[0])]
    state=repo.get_runtime('scope:'+scope.scope_id)
    assert state.combinations[ids[0]].last_browser_result=='ACCESS_RATE_LIMIT'
    # Existing half-open business path supplies the actual recovery proof.
    _,ready,_=await service.health.candidates(state.runtime_key,
        service._resolve_request(AccessRequest(operation_id='probe',url='https://www.investing.com/equities/intel-corp-news',
            purpose='CRAWLER',mode='BROWSER',origin_scope_id=scope.scope_id)).access.combinations,
        excluded=set(),transport=AccessMode.BROWSER,purpose=SitePurpose.CRAWLER)
    assert ids[0] in {c.identity_id for c in ready}
    state=repo.get_runtime(state.runtime_key)
    await service.health.mark_success(state.runtime_key,ids[0],assigned_generation=state.generation,transport=AccessMode.BROWSER)
    assert repo.get_runtime(state.runtime_key).combinations[ids[0]].last_browser_result=='SUCCESS'


@pytest.mark.asyncio
async def test_real_response_path_schedules_switch_without_reporting_false_success(pool,monkeypatch):
    repo, service, _, scope, ids, live, order=pool
    async def attempt(request,resolved,combination,profile,egress):
        return RuntimeResponse(429,request.url,{},'',retry_after_seconds=1800),FailureCategory.ACCESS_RATE_LIMIT,'http_429',1
    service._attempt=AsyncMock(side_effect=attempt)
    monkeypatch.setattr(service,'_auth_required',lambda *a:False)
    request=AccessRequest(operation_id='actual-429',url='https://www.investing.com/equities/intel-corp-news',
        purpose='CRAWLER',mode='BROWSER',origin_scope_id=scope.scope_id,
        excluded_combinations=[ids[1]],recipe_parameters={'ticker':'INTC'})
    result=await service._execute_uncached(request)
    assert result.disposition.value=='ACCESS_EXHAUSTED'
    assert result.failure_category is FailureCategory.ACCESS_RATE_LIMIT
    assert result.retry_not_before < utc_now()+timedelta(seconds=5)
    await service.failover.tasks[(scope.scope_id,'COLD_STANDBY')]
    assert live=={ids[1],ids[2]}
    state=repo.get_runtime('scope:'+scope.scope_id)
    assert state.combinations[ids[0]].cooldown_until >= utc_now()+timedelta(seconds=1790)


@pytest.mark.asyncio
@pytest.mark.parametrize('purpose',['CRAWLER','BODY'])
async def test_first_ordinary_cold_request_can_prove_itself_without_extra_canary(pool,monkeypatch,purpose):
    repo,service,_,scope,ids,_,_=pool
    await limited(pool,ids[0]);await investing_standby.schedule(service,scope)
    service._attempt=AsyncMock(return_value=(RuntimeResponse(200,'https://www.investing.com/equities/intel-corp-news',{},'valid document',body_quality='FULL'),None,'ok',1))
    monkeypatch.setattr(service,'_auth_required',lambda *a:False)
    request=AccessRequest(operation_id='cold-first-proof',url='https://www.investing.com/equities/intel-corp-news',
        purpose=purpose,mode='BROWSER',origin_scope_id=scope.scope_id,
        excluded_combinations=[ids[1]],recipe_parameters={'ticker':'INTC'})
    result=await service._execute_uncached(request)
    assert result.disposition.value=='SUCCESS'
    assert service._attempt.await_count==1
    assert repo.get_runtime('scope:'+scope.scope_id).combinations[ids[2]].last_browser_result=='SUCCESS'


@pytest.mark.asyncio
async def test_independent_concurrent_429_is_not_lost_to_other_members_generation(pool):
    repo,service,_,scope,ids,_,_=pool
    state=repo.get_runtime('scope:'+scope.scope_id)
    state.active_combination_id=ids[0]
    repo.save_runtime(state,expected_generation=state.generation)
    generation=state.generation
    for i in ids[:2]:
        await service.health.mark_failure(state.runtime_key,i,FailureCategory.ACCESS_RATE_LIMIT,'http_429',
            assigned_generation=generation,assigned_browser_at=None,transport=AccessMode.BROWSER)
    state=repo.get_runtime(state.runtime_key)
    assert all(state.combinations[i].state=='COOLDOWN' for i in ids[:2])
    until=state.combinations[ids[0]].cooldown_until
    await service.health.mark_failure(state.runtime_key,ids[0],FailureCategory.ACCESS_RATE_LIMIT,'http_429',
        assigned_generation=generation,assigned_browser_at=None,transport=AccessMode.BROWSER,retry_after_seconds=9999)
    assert repo.get_runtime(state.runtime_key).combinations[ids[0]].cooldown_until==until


def test_configuration_is_explicit_and_bounded():
    with pytest.raises(ValueError,match='Investing'):
        SourceAccessScope(scope_id='source:other',source_id='other',owner_site_id='reuters',
            primary_identity_id='a',fallback_identity_id='b',verification_plan={'cold_standby_identity_ids':['c']})


@pytest.mark.asyncio
async def test_cancelled_switch_releases_admission_and_does_not_start_spare(pool):
    _,service,_,scope,ids,live,order=pool
    await limited(pool,ids[0])
    key='scope:'+scope.scope_id;service._scope_inflight[key]=1
    task=investing_standby.schedule(service,scope)
    await asyncio.sleep(.06)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert not service._switching_scopes and not order and live==set(ids[:2])


@pytest.mark.asyncio
async def test_existing_strict_runtime_readers_accept_persisted_routing(pool):
    repo,service,_,scope,ids,_,_=pool
    await limited(pool,ids[0]);await investing_standby.schedule(service,scope)
    raw=json.loads(repo._connection.execute('select data_json from site_runtime where runtime_key=?',
        ('scope:'+scope.scope_id,)).fetchone()[0])
    assert 'active_pool_identity_ids' not in raw
    assert set(raw)=={'runtime_key','active_combination_id','combinations','generation','updated_at'}
    assert raw['combinations'][ids[0]]['capabilities']['POOL_ROUTING']['active_identity_ids']==[ids[2],ids[1]]


def test_first_rollout_format_migrates_without_losing_active_pair_or_cooldown(pool):
    repo,_,_,scope,ids,_,_=pool
    key='scope:'+scope.scope_id;state=repo.get_runtime(key)
    raw=state.model_dump(mode='json');raw['active_pool_identity_ids']=[ids[2],ids[1]]
    with repo.transaction() as connection:
        connection.execute('insert or replace into site_runtime values(?,?,?,?)',
            (key,json.dumps(raw),state.generation,utc_now().isoformat()))
    assert investing_standby.migrate_legacy_runtime(repo)==1
    state=repo.get_runtime(key)
    assert scope_active_identity_ids(scope,state)==[ids[2],ids[1]]
    assert investing_standby.migrate_legacy_runtime(repo)==0

def lost_cold_challenge(store,scope,identity_id):
    from doxagent.site_strategy.governance_models import ChallengeTask,OwnedBrowserTarget
    target=store.save_target(OwnedBrowserTarget(identity_id=identity_id,browser_instance_id='old-'+identity_id,
        worker_epoch=1,target_id='lost-'+identity_id,state='LIVE'))
    task=store.handoff_challenge(ChallengeTask(scope_id=scope.scope_id,identity_id=identity_id,site_id='investing',
        purpose='CRAWLER',operation_id='old',original_url='https://www.investing.com/equities/natera-inc-news',
        original_target_id=target.target_id,browser_instance_id=target.browser_instance_id,
        allocation_id=target.allocation_id,reason='challenge_required',recovery_id='old-recovery'))
    store.save_target(store.get_target(target.allocation_id).model_copy(update={'state':'LOST'}))
    return store.save_challenge(task.model_copy(update={'state':'TARGET_LOST'}))


@pytest.mark.asyncio
@pytest.mark.parametrize('action',['OPEN_LOGIN','REOPEN_LOST_CHALLENGE'])
async def test_human_cold_maintenance_borrows_existing_slot_without_proving_health(pool,action):
    from doxagent.site_strategy.maintenance import MaintenanceController
    from doxagent.site_strategy.governance_models import MaintenanceOperation,OwnedBrowserTarget
    repo,service,store,scope,ids,live,order=pool
    task=lost_cold_challenge(store,scope,ids[2])
    async def opened(*args,**kwargs):
        assert order==[('stop',ids[1]),('start',ids[2])]
        assert live=={ids[0],ids[2]}
        target=store.save_target(OwnedBrowserTarget(identity_id=ids[2],browser_instance_id='new',
            worker_epoch=1,target_id='human-page',state='LIVE',owner_kind='LOGIN'))
        return {'login_token':'human','target_id':'human-page','browser_instance_id':'new',
            'allocation_id':target.allocation_id,'viewer_ready':True}
    service.open_identity_login=AsyncMock(side_effect=opened)
    service.runtime.open_login=AsyncMock(side_effect=opened)
    op=MaintenanceOperation(action=action,idempotency_key=action,scope_id=scope.scope_id,
        identity_id=ids[2],task_id=task.task_id,deadline_at=utc_now()+timedelta(seconds=40))
    result=await MaintenanceController(service)._dispatch(op)
    assert result['stage']=='VIEWER_READY'
    session=store.get_session(result['session_id'])
    assert session.state=='OPEN' and session.identity_id==ids[2]
    assert store.get_scope(scope.scope_id).revision==scope.revision
    assert repo.get_runtime('scope:'+scope.scope_id).combinations.get(ids[2])is None
    assert store.current_challenge(ids[2])is not None

@pytest.mark.asyncio
@pytest.mark.parametrize('blocked',['stop_failed','protected','cooldown'])
async def test_manual_cold_slot_refuses_unsafe_handoff(pool,blocked):
    from doxagent.site_strategy.maintenance import MaintenanceController
    repo,service,store,scope,ids,live,order=pool
    if blocked=='stop_failed':service.runtime.browser_runtimes.stop_identity=AsyncMock(return_value=False)
    elif blocked=='cooldown':await limited(pool,ids[2],retry=1800)
    else:
        for member in ids[:2]:
            lost_cold_challenge(store,scope,member)
    with pytest.raises(RuntimeError,match='maintenance_active_slot_unavailable'):
        await MaintenanceController(service)._prepare_cold_maintenance(scope,ids[2])
    assert live==set(ids[:2])
    service.runtime.browser_runtimes.prewarm.assert_not_awaited()
    assert not service._switching_scopes

@pytest.mark.asyncio
async def test_human_slot_waits_only_for_retired_browser_not_scope_backlog(pool):
    from doxagent.site_strategy.maintenance import MaintenanceController
    repo,service,_,scope,ids,live,order=pool
    service._scope_inflight['scope:'+scope.scope_id]=1
    async with service.profile_use.business(ids[1],browser=True):
        task=asyncio.create_task(MaintenanceController(service)._prepare_cold_maintenance(scope,ids[2]))
        await asyncio.sleep(.06)
        assert not order
    await asyncio.wait_for(task,1)
    assert service._scope_inflight['scope:'+scope.scope_id]==1
    assert order==[('stop',ids[1]),('start',ids[2])]
    assert live=={ids[0],ids[2]} and not service.profile_use._exclusive


@pytest.mark.asyncio
async def test_one_429_does_not_replay_on_healthy_pool_member(pool, monkeypatch):
    repo, service, _, scope, ids, live, order = pool
    async def limited_request(request, resolved, combination, profile, egress):
        return RuntimeResponse(429, request.url, {}, '', retry_after_seconds=1800), FailureCategory.ACCESS_RATE_LIMIT, 'http_429', 1
    service._attempt = AsyncMock(side_effect=limited_request)
    monkeypatch.setattr(service, '_auth_required', lambda *a: False)
    result = await service._execute_uncached(AccessRequest(operation_id='limited',
        url='https://www.investing.com/equities/intel-corp-news', purpose='CRAWLER',
        mode='BROWSER', origin_scope_id=scope.scope_id, recipe_parameters={'ticker':'INTC'}))
    assert result.failure_category is FailureCategory.ACCESS_RATE_LIMIT
    assert service._attempt.await_count == 1
    await service.failover.tasks[(scope.scope_id,'COLD_STANDBY')]
    assert len(live) == 2


def test_degraded_capacity_does_not_push_full_peak_onto_survivor():
    from types import SimpleNamespace
    from doxagent.site_strategy.service import _pool_interval
    scope = SimpleNamespace(source_id='investing_ticker_news',
        verification_plan={'active_identity_count': 3, 'min_parallel_interval_ms': 500})
    assert [_pool_interval(scope,n) for n in (3,2,1)] == [500,750,1500]
