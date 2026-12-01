from types import SimpleNamespace
from unittest.mock import AsyncMock
from doxagent.site_strategy.governance_models import SourceAccessScope
from doxagent.site_strategy.governance_repository import GovernanceRepository
from tests.test_reuters_dual_active import setup


async def test_investing_pool_preserves_shared_interval_and_four_slot_envelope(setup,monkeypatch):
    repo,service,store,original,request,resolved,attempts=setup
    scope=SourceAccessScope(scope_id='source:investing_ticker_news',source_id='investing_ticker_news',
        owner_site_id='investing',primary_identity_id=original.primary_identity_id,
        fallback_identity_id=original.fallback_identity_id,verification_plan={
            'crawler_routing':'active_pool','max_parallel_concurrency':4,'min_parallel_interval_ms':500})
    for member in (scope.primary_identity_id,scope.fallback_identity_id):
        identity=repo.get_identity(member)
        repo.apply_identity(identity.model_copy(update={'access':identity.access.model_copy(update={
            'max_concurrency':2,'min_interval_ms':500})}),expected_revision=identity.revision,actor='test')
    monkeypatch.setattr(GovernanceRepository,'get_scope',lambda self,key:scope)
    from doxagent.site_strategy.schema import AccessCombination
    combinations=[AccessCombination(id=m,identity_id=m) for m in (scope.primary_identity_id,scope.fallback_identity_id)]
    monkeypatch.setattr(service,'_purpose_combinations',lambda *a:combinations)
    monkeypatch.setattr(service.health,'candidates',AsyncMock(return_value=(None,combinations,None)))
    resolved=resolved.model_copy(update={'site_id':'investing','runtime_key':'scope:'+scope.scope_id,
        'match_evidence':{'scope_id':scope.scope_id},'access':resolved.access.model_copy(update={
            'min_interval_ms':500,'max_concurrency':8})})
    monkeypatch.setattr(service,'_resolve_request',lambda _:resolved)
    selected=[]
    async def execute(request,*,resolved,preferred_identity=None):
        selected.append((preferred_identity,resolved.access.max_concurrency,resolved.access.min_interval_ms))
        return SimpleNamespace(stage_timings={},model_copy=lambda **kw:SimpleNamespace(**kw['update']))
    monkeypatch.setattr(service,'_execute_uncached_selected',execute)
    request=request.model_copy(update={'recipe_parameters':{'ticker':'MU'}})
    for i in range(4):await service._execute_uncached(request)
    assert {x[0] for x in selected}=={scope.primary_identity_id,scope.fallback_identity_id}
    assert all(x[1:]==(4,500) for x in selected)
    monkeypatch.setattr(service.failover,'candidate_status',lambda _,member,purpose:{
        'selectable':member==scope.primary_identity_id,'eligible':False,'skip_reasons':['maintenance']})
    selected.clear()
    await service._execute_uncached(request)
    assert selected==[(scope.primary_identity_id,2,500)]
