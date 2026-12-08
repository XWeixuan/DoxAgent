"""Behavioral regressions for source latency fixes; no production IO."""
import asyncio
import json
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from doxagent.site_strategy.budget import JointBudget,AdmissionDeferred
from doxagent.site_strategy.schema import SitePurpose
from doxagent.message_bus_v2.relevance import PreparedText,_match
from doxagent.message_bus_v2.monitoring_terms import L2Term

def permit(budget,key,identity='one',timeout=.2):
    return budget.permit(SitePurpose.BODY,site_key=identity,identity_id=identity,
        site_max_concurrency=1,identity_max_concurrency=1,site_min_interval_ms=0,
        identity_min_interval_ms=0,timeout_seconds=timeout,task_key=key,
        ready_since='2026-12-07T17:00:56+00:00')

async def test_expired_rpc_demand_never_reserves_idle_capacity():
    budget=JointBudget(max_concurrency=1)
    async with permit(budget,'owner'):
        for key in ('a','b','c'):
            with pytest.raises(AdmissionDeferred):
                async with permit(budget,key,timeout=.06):pass
            assert not budget._waiters
    for key in ('c','a','b'):
        async with permit(budget,key):assert budget._active==1
    assert budget._active==0 and not budget._waiters

async def test_attached_waiter_receives_real_release_without_durable_requeue():
    budget=JointBudget(max_concurrency=1);entered=asyncio.Event()
    async def next_one():
        async with permit(budget,'next',timeout=1):entered.set()
    async with permit(budget,'owner'):
        task=asyncio.create_task(next_one());await asyncio.sleep(.02)
        assert not entered.is_set() and len(budget._waiters)==1
    await asyncio.wait_for(task,.2)
    assert entered.is_set() and budget._active==0

def test_compiled_rules_survive_library_cache_churn_and_do_not_change_config(monkeypatch):
    from doxagent.message_bus_v2 import relevance
    rules=[L2Term(regex=f'item{i}',field='body') for i in range(550)]
    snapshots=[r.model_dump(mode='json') for r in rules]
    original=relevance.regex.compile;calls=[]
    def compile(*args,**kwargs):calls.append(args);return original(*args,**kwargs)
    monkeypatch.setattr(relevance.regex,'compile',compile)
    view=PreparedText(SimpleNamespace(title='',summary='',body='item1 item549'))
    one=[_match(r,view) for r in rules]
    two=[_match(r,view) for r in rules]
    assert one==two and len(calls)==550
    assert [r.model_dump(mode='json') for r in rules]==snapshots

async def test_query_limit_excludes_live_articles_before_compact_expansion(tmp_path):
    from tests.test_cross_source_live_dedup import capture,input_message,Extractor,drain
    from tests.test_content_enrichment_hub import _setup
    from doxagent.message_bus_v2.live import LiveQueue
    repo,bus,_,_=_setup(tmp_path);bus.live_queue=LiveQueue(bus)
    pipeline=(repo,bus,Extractor())
    for i in range(3):capture(pipeline,'finnhub_company_news',input_message(i,f'https://example.test/news/{i}',title=f'Micron item {i}'))
    await __import__('doxagent.content_enrichment.service',fromlist=['ContentEnrichmentHub']).ContentEnrichmentHub(repo,bus,extractor=pipeline[2]).run_once()
    live=bus.live_queue.repository
    first=live.deliveries(limit=1)
    assert len(first)==1
    second=live.deliveries(limit=1,exclude_articles=(first[0]['article_key'],))
    assert len(second)==1 and first[0]['article_key']!=second[0]['article_key']

async def test_slow_profile_db_does_not_hold_another_profiles_condition(tmp_path,monkeypatch):
    from doxagent.site_strategy.service import ProfileUseCoordinator
    from doxagent.site_strategy.schema import ProfileOperationalState
    from doxagent.site_strategy import service
    class Repo:
        def get_profile(self,key):return SimpleNamespace(operational_state=ProfileOperationalState.AVAILABLE)
    owner=ProfileUseCoordinator(Repo());started=asyncio.Event();release=asyncio.Event()
    async def io(fn,*args,**kwargs):
        if args==('slow',):started.set();await release.wait()
        return fn(*args,**kwargs)
    monkeypatch.setattr(service,'registry_io',io)
    async def slow():
        async with owner.business('slow'):pass
    task=asyncio.create_task(slow());await started.wait()
    async with asyncio.timeout(.2):
        async with owner.business('healthy'):assert owner._active.get('healthy')==1
    release.set();await task
    assert not owner._active


async def test_cancelled_viewer_waiter_does_not_clear_existing_profile_owner():
    from doxagent.site_strategy.service import ProfileUseCoordinator
    owner=ProfileUseCoordinator(SimpleNamespace())
    owner._maintenance_profile='human'
    async with owner._profile_condition('human'):
        waiting=asyncio.create_task(owner.recover_maintenance('human','new-viewer'))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):await waiting
    assert owner._maintenance_profile=='human'


async def test_site_public_http_has_real_expanded_role_capacity(monkeypatch):
    from doxagent.message_bus_v2 import execution_capacity,publisher_http
    monkeypatch.setattr(execution_capacity,'ENABLED',True)
    assert publisher_http.http_budget('site_crawler')._value==64
    assert publisher_http.http_budget('site_body')._value==32


def test_capacity_alert_uses_effective_profile_not_old_source_record(monkeypatch):
    from doxagent.message_bus_v2 import execution_capacity,pressure
    from doxagent.message_bus_v2.scheduler import GlobalPollScheduler
    from doxagent.message_bus_v2.manifests import initial_sources
    monkeypatch.setattr(execution_capacity,'ENABLED',True)
    monkeypatch.setattr(pressure,'background_allowed',lambda:True)
    source=next(s for s in initial_sources() if s.source_id=='finnhub_company_news')
    owner=object.__new__(GlobalPollScheduler);alerts=[];resolved=[]
    owner.repository=SimpleNamespace(list_sources=lambda:[source],upsert_alert=alerts.append,resolve_alert=resolved.append)
    owner._source_demand={source.source_id:10}
    owner._limiters={source.source_id:(source.scheduler_constraints.model_copy(update={'max_concurrency':64,'minimum_request_gap_seconds':0}),SimpleNamespace(cost=SimpleNamespace(seconds=1)))}
    owner._write_capacity_alerts([(source,SimpleNamespace(polling=SimpleNamespace(target_interval_seconds=20)))])
    assert not alerts and 'scheduler_capacity:'+source.source_id in resolved

async def test_public_http_nested_reader_has_one_role_and_charges_real_execution():
    from doxagent.monitoring.media_enrichment import DomainFetchController
    from doxagent.message_bus_v2 import publisher_http as ph
    from doxagent.content_enrichment.budget import CURRENT,ExecutionBudget
    loop=asyncio.get_running_loop();role=asyncio.Semaphore(1)
    ph._BUDGETS[loop]={'body':role}
    owner=DomainFetchController(public_concurrency=16,role='body')
    budget=ExecutionBudget();token=CURRENT.set(budget)
    try:
        async with asyncio.timeout(2):
            async with owner.enter('https://publisher.invalid/story',phase='reader'):
                async with owner.enter('https://reader.invalid/story',phase='reader'):
                    await asyncio.sleep(.04)
                    assert role._value==0
        assert budget.spent_ms>=20
        assert role._value==1
    finally:CURRENT.reset(token)


def test_one_hostname_can_fill_all_free_materializers(tmp_path):
    from tests.test_content_enrichment_hub import _setup
    from doxagent.message_bus_v2.live_repository import LiveRepository
    from doxagent.message_bus_v2.schema import utc_now
    repo, _, _, _ = _setup(tmp_path)
    live = LiveRepository(repo); live.install()
    at = utc_now().isoformat()
    with repo.transaction() as db:
        for i in range(12):
            db.execute('INSERT INTO live_articles(article_key,source_id,url,publisher,material_hint,first_seen_at,input_ref,state,due_at,work_kind) VALUES(?,?,?,?,?,?,?,?,?,?)',
                (str(i),'news','https://one.invalid/'+str(i),'one.invalid',str(i),at,'{}','FETCH_DUE',at,'new_article'))
    assert len(live.claim_candidates(limit=8)) == 8


def test_capacity_migration_preserves_exact_proofs_and_recovery_not_auth(tmp_path):
    import importlib.util
    from pathlib import Path
    from doxagent.site_strategy.repository import SiteStrategyRepository
    from doxagent.site_strategy.schema import BrowserIdentitySpec,ProxyEgress,SiteStrategySpec,DomainRule,CombinationRuntime
    from doxagent.site_strategy.governance_models import SourceAccessScope,BrowserRecovery
    from doxagent.site_strategy.governance_repository import GovernanceRepository,capability_fingerprint
    spec=importlib.util.spec_from_file_location('capacity_migration',Path(__file__).parents[1]/'scripts/ops/migrate_source_latency.py')
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    repo=SiteStrategyRepository(tmp_path/'site.sqlite3');g=GovernanceRepository(repo)
    repo.upsert_egress(ProxyEgress(egress_id='direct',node_ref='DIRECT',node_fingerprint='direct',endpoint='http://127.0.0.1:12348',listener_port=12348))
    cases=[('publisher:newsfile','newsfile',None),('source:investorshub_ticker_news','investorshub','investorshub_ticker_news'),
           ('source:investing_ticker_news','investing','investing_ticker_news'),('source:yahoo_finance_news','yahoo_finance','yahoo_finance_news')]
    for scope_id,site_id,source_id in cases:
        identity=repo.apply_identity(BrowserIdentitySpec(identity_id=site_id,profile_id=site_id,egress_id='direct'),expected_revision=None,actor='test')
        repo.apply_strategy(SiteStrategySpec(site_id=site_id,domains=[DomainRule(host=site_id.replace('_','-')+'.invalid')]),expected_revision=None,actor='test')
        scope=g.apply_scope(SourceAccessScope(scope_id=scope_id,owner_site_id=site_id,source_id=source_id,primary_identity_id=site_id),None)
        fp=capability_fingerprint(repo,scope,identity,repo.get_egress('direct'))
        state=repo.get_runtime('scope:'+scope_id)
        state.combinations[site_id]=CombinationRuntime(capabilities={
            'BODY':{'fingerprint':fp,'result':'FULL','checked_at':'2026-12-07T12:00:00+00:00','state':'VERIFIED_WARM'},
            'CRAWLER':{'fingerprint':'already-invalid','result':'READY'}})
        repo.save_runtime(state,expected_generation=0)
        with repo.transaction() as db:
            g._write_recovery(db,BrowserRecovery(identity_id=site_id,scope_id=scope_id,site_id=site_id,fingerprint=fp))
    dry=migration.migrate_site(repo)
    assert not dry['applied'] and repo.get_identity('newsfile').revision==1
    changed=migration.migrate_site(repo,apply=True,receipt=tmp_path/'receipt.json')
    assert changed['preserved_proofs']==4 and changed['preserved_recoveries']==4
    for scope_id,site_id,_ in cases:
        state=repo.get_runtime('scope:'+scope_id)
        actual=state.combinations[site_id].capabilities
        new=capability_fingerprint(repo,g.get_scope(scope_id),repo.get_identity(site_id),repo.get_egress('direct'))
        assert actual['BODY']['fingerprint']==new==g.get_recovery(site_id).fingerprint
        assert actual['BODY']['checked_at']=='2026-12-07T12:00:00+00:00'
        assert actual['CRAWLER']['fingerprint']=='already-invalid'
        assert repo.get_site_identity_auth(site_id,site_id).auth_state.value=='UNKNOWN'
    again=migration.migrate_site(repo,apply=True)
    assert not again['identities'] and again['preserved_proofs']==0
    old=json.loads((tmp_path/'receipt.json').read_text())['before']
    reverted=migration.migrate_site(repo,apply=True,restore=old)
    assert reverted['preserved_proofs']==4 and repo.get_identity('newsfile').access.max_concurrency==1
    assert repo.get_identity('newsfile').revision==3
    for scope_id,site_id,_ in cases:
        capability=repo.get_runtime('scope:'+scope_id).combinations[site_id].capabilities['BODY']
        assert capability['fingerprint']==capability_fingerprint(repo,g.get_scope(scope_id),repo.get_identity(site_id),repo.get_egress('direct'))
        assert capability['checked_at']=='2026-12-07T12:00:00+00:00'
    repo.close()
