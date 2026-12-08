"""Execution/transaction regressions; no external sites or production data."""
import asyncio
import sqlite3
import threading
from types import SimpleNamespace

import pytest


async def test_body_document_navigation_race_keeps_same_visit():
    import time
    from pathlib import Path
    from doxagent.site_strategy.runtime import SiteAccessRuntime
    class Page:
        url='https://fixture.invalid/article'
        calls=0
        def is_closed(self):return False
        async def content(self):
            self.calls+=1
            if self.calls==1:raise RuntimeError('Unable to retrieve content because the page is navigating and changing the content.')
            return (Path(__file__).parent/'fixtures/execution_efficiency/article.html').read_text()
    page=Page();response=SimpleNamespace(status=200,url=page.url)
    resolved=SimpleNamespace(body=SimpleNamespace(ref='builtin:generic@1',parameters={'body_xpath':['//article']}),auth=SimpleNamespace(requirement='none'))
    request=SimpleNamespace(recipe_parameters={})
    runtime=SiteAccessRuntime.__new__(SiteAccessRuntime)
    html,actual=await runtime._body_ready_document(page,response,lambda:response,resolved,request,time.monotonic()+1)
    assert page.calls==2 and actual is response and '<article>' in html


def test_read_ingest_retains_frozen_processing_clock_without_worker_state(tmp_path):
    from doxagent.v2_read.repository import ReadStore
    store=ReadStore(tmp_path/'read.db');store.migrate()
    clock='2026-12-09T01:00:00+00:00'
    store.ingest('bus','processing-clock',[{'kind':'native:live_deliveries','ticker':'MU',
        'id':'article:MU','parent':'article','source_id':'news','data':{
            'standard_id':'s','first_discovered_at':clock,'consumable_at':clock,
            'processing_started_at':clock,'processing_input_revision':2,'claim_token':'must-drop'}}])
    with store.connect() as db:
        import json
        data=json.loads(db.execute("SELECT payload FROM object_current WHERE kind='native:live_deliveries' AND ticker='MU' AND id='article:MU'").fetchone()[0])
    assert data['processing_started_at']==clock and data['processing_input_revision']==2
    assert 'claim_token' not in data


async def test_real_worker_ensure_reads_registry_before_revision_gate():
    from doxagent.site_strategy.worker_manager import IdentityWorkerManager,IdentityOperationError
    manager=IdentityWorkerManager.__new__(IdentityWorkerManager)
    manager.restarting=set()
    manager.repository=SimpleNamespace(get_identity=lambda _:SimpleNamespace(revision=2))
    identity=SimpleNamespace(identity_id='i',owner_scope_id='publisher:test',revision=1)
    with pytest.raises(IdentityOperationError,match='identity_configuration_changed_requires_drain'):
        await manager.ensure(identity,None)


async def test_page_pressure_reclaims_only_idle_body_and_releases_real_slot():
    from unittest.mock import AsyncMock
    from doxagent.site_strategy.browser_runtime import BrowserRuntimeManager
    from doxagent.site_strategy.fetch_anchors import FetchAnchor, FetchAnchors
    from doxagent.site_strategy.schema import BrowserIdentitySpec
    identity=BrowserIdentitySpec(identity_id='i',profile_id='i',egress_id='e')
    inner=SimpleNamespace(page=SimpleNamespace(is_closed=lambda:False),
                          browser_cdp=None,provenance=None,__aexit__=AsyncMock())
    adapter=SimpleNamespace(page=AsyncMock(return_value=inner))
    manager=BrowserRuntimeManager(adapter,None,max_pages=1)
    anchors=FetchAnchors()
    manager.release_idle_body=anchors.release_idle_body
    egress=SimpleNamespace(egress_id='e')
    lease=await manager.page(identity,egress)
    gate=SimpleNamespace(blocked=False,close=AsyncMock())
    anchor=FetchAnchor(lease,lease.page,gate,None,1,'e',1,purpose='BODY')
    assert anchors.put(identity,anchor,freeze=False,limit=4)
    assert manager._page_slots.locked()
    replacement=await asyncio.wait_for(manager.page(identity,egress),1)
    assert anchor.closed and not anchors.idle
    inner.__aexit__.assert_awaited_once()
    assert manager._page_slots.locked()  # replacement still actually owns it
    await replacement.__aexit__(None,None,None)
    assert not manager._page_slots.locked()


async def test_idle_body_reclaim_preserves_listing_and_borrowed_page():
    from unittest.mock import AsyncMock
    from doxagent.site_strategy.fetch_anchors import FetchAnchor, FetchAnchors
    anchors=FetchAnchors()
    identity=SimpleNamespace(identity_id='i',revision=1)
    gate=SimpleNamespace(blocked=False,close=AsyncMock())
    def page(purpose,created):
        return FetchAnchor(SimpleNamespace(__aexit__=AsyncMock()),
                           SimpleNamespace(is_closed=lambda:False),gate,None,1,'e',created,purpose=purpose)
    listing,old,new=page('CRAWLER',0),page('BODY',1),page('BODY',2)
    for anchor in (listing,old,new):
        assert anchors.put(identity,anchor,freeze=False,limit=4)
    borrowed=await anchors.take(identity,SimpleNamespace(egress_id='e'),purpose='BODY')
    assert borrowed is new
    assert await anchors.release_idle_body()
    assert old.closed and not listing.closed and not borrowed.closed
    assert not await anchors.release_idle_body()
    await anchors._close(borrowed)
    await anchors.close()


async def test_managed_process_pressure_yields_idle_anchor_outside_pool_lock():
    from collections import OrderedDict
    from unittest.mock import AsyncMock
    from doxagent.site_strategy.runtime import PersistentBrowserPool
    pool=PersistentBrowserPool.__new__(PersistentBrowserPool)
    pool._lock=asyncio.Lock()
    pool._stopping=False
    pool._starting=0
    pool.max_processes=1
    victim=SimpleNamespace(active_pages=1,closing=False)
    pool._entries=OrderedDict(old=victim)
    async def reclaim():
        assert not pool._lock.locked()
        victim.active_pages=0
        return True
    pool.release_idle_body=reclaim
    pool._close_entry=AsyncMock(side_effect=RuntimeError('retired-for-cold-work'))
    with pytest.raises(RuntimeError,match='retired-for-cold-work'):
        await pool._entry_serialized(SimpleNamespace(profile_id='new'),None)
    pool._close_entry.assert_awaited_once_with(victim,reason='capacity_or_egress_change')


async def test_writer_reuses_handle_and_rolls_back_failed_callback(tmp_path):
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.storage_lane import StorageLane
    repo = MessageBusV2Repository(tmp_path/'bus.db')
    lane = StorageLane()
    def write(fail=False):
        with repo.transaction() as db:
            db.execute('CREATE TABLE IF NOT EXISTS probe(value INTEGER)')
            db.execute('INSERT INTO probe VALUES(1)')
            if fail:
                raise ValueError('rollback')
    await lane.call(repo.writer_work, write)
    with pytest.raises(ValueError):
        await lane.call(repo.writer_work, write, True)
    await lane.call(repo.writer_work, write)
    assert len(repo._writer_handles)==1
    with repo._connect() as db:
        assert db.execute('SELECT count(*) FROM probe').fetchone()[0]==2
    await lane.close()
    repo.close()


async def test_active_spool_is_not_submitted_by_recovery(tmp_path):
    from doxagent.message_bus_v2.live import LiveQueue
    class Storage:
        async def prepare(self,*args):
            return [dict(key='a',input_revision=1,token='t')]
        async def read(self,*args):
            raise AssertionError('active result must not enter recovery')
    queue=LiveQueue.__new__(LiveQueue)
    queue.bus=SimpleNamespace(storage=Storage())
    queue.repository=SimpleNamespace(pending_spool=lambda key:None)
    queue._spool_replay_at=0
    queue.active_claims={('a','1','t')}
    assert await queue.claim(0)==[]


def test_reuse_plan_is_two_unique_lookups():
    db=sqlite3.connect(':memory:')
    db.executescript('CREATE TABLE live_articles(article_key TEXT PRIMARY KEY,result_ref TEXT,outcome TEXT);'
                     'CREATE TABLE live_origins(origin_key TEXT PRIMARY KEY,article_key TEXT);')
    plan=[r[3] for r in db.execute("EXPLAIN QUERY PLAN SELECT a.* FROM live_articles a WHERE a.article_key=coalesce((SELECT article_key FROM live_origins WHERE origin_key=?),?) AND a.result_ref IS NOT NULL AND a.outcome IN ('FULL','SHORT_FULL')",('canonical:k','k'))]
    assert not any('SCAN ' in r for r in plan)
    assert sum('SEARCH ' in r for r in plan)==2


async def test_reader_stage_cap_covers_entire_response():
    from doxagent.content_enrichment.google_access import GooglePublicAccess
    from doxagent.content_enrichment.budget import STAGE_CAP
    class Client:
        async def get(self,*args,**kwargs):
            await asyncio.sleep(.15)
            raise AssertionError('Reader phase did not terminate')
    reader=GooglePublicAccess()
    reader._client=Client()
    token=STAGE_CAP.set(.02)
    try:
        with pytest.raises(TimeoutError):
            await reader.read('https://www.example.com/news/test','reader',[])
    finally:
        STAGE_CAP.reset(token)


def test_auxiliary_transaction_does_not_wait_on_core_writer(tmp_path):
    from doxagent.site_strategy.repository import SiteStrategyRepository
    repo=SiteStrategyRepository(tmp_path/'site.db')
    ready=threading.Event();release=threading.Event()
    def owner():
        with repo._lock:
            ready.set();release.wait(2)
    thread=threading.Thread(target=owner);thread.start();assert ready.wait(1)
    try:
        with pytest.raises(sqlite3.OperationalError,match='auxiliary_busy'):
            with repo.maintenance_transaction():
                raise AssertionError('must not acquire core writer')
    finally:
        release.set();thread.join();repo.close()


async def test_real_chrome_full_body_does_not_wait_for_unrelated_script():
    from pathlib import Path
    import time
    from playwright.async_api import async_playwright, Error
    from doxagent.site_strategy.runtime import SiteAccessRuntime
    from doxagent.site_strategy.verification import validate_capture
    from doxagent.site_strategy.runtime import RuntimeResponse
    html=(Path(__file__).parent/'fixtures/execution_efficiency/article.html').read_text()
    resolved=SimpleNamespace(body=SimpleNamespace(ref='builtin:generic@1',parameters={'body_xpath':['//article']}),
                             auth=SimpleNamespace(requirement='none'))
    request=SimpleNamespace(recipe_parameters={})
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(headless=True)
        try:
            context=await browser.new_context()
            async def respond(route):
                if route.request.url.endswith('slow.js'):
                    await asyncio.sleep(5)
                    try:
                        await route.fulfill(body='void 0',content_type='application/javascript')
                    except Error:
                        pass  # The successful operation has already closed its own fixture.
                else:
                    await route.fulfill(body=html,content_type='text/html')
            await context.route('**/*',respond)
            page=await context.new_page()
            response=await page.goto('https://fixture.invalid/article',wait_until='commit')
            runtime=SiteAccessRuntime.__new__(SiteAccessRuntime)
            captured,_=await runtime._body_ready_document(page,response,lambda:response,resolved,request,time.monotonic()+3)
            assert await page.evaluate('document.readyState')=='loading'
            assert validate_capture(RuntimeResponse(200,page.url,{},body=captured),resolved).body=='FULL'
        finally:
            await browser.close()
        assert not browser.is_connected()


def test_bootstrap_recognizers_agree_without_rejecting_article():
    from doxagent.site_strategy.challenge_detection import assess
    from doxagent.content_enrichment.quality import inspect_html
    html='<html><script>awsWafCookieDomainList=[]; gokuProps={};</script></html>'
    assert inspect_html(html,'https://example.test/article','',generic_extraction=False).access_reason=='render_required'
    result=assess(html,status=202)
    assert (result.kind,result.handling_mode)==('AUTO_CHECK','AUTO')
    article=html.replace('</html>','<article><p>Normal business document.</p></article></html>')
    assert assess(article,status=200).policy_reason!='automatic_render_bootstrap'


def test_input_expiry_is_independent_of_physical_gc(tmp_path):
    from datetime import timedelta
    from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
    from doxagent.message_bus_v2.schema import utc_now
    store=AcquisitionStore(tmp_path/'acq.db',initialize=True)
    source=SimpleNamespace(source_id='s',version=1)
    binding=SimpleNamespace(binding_id='b',ticker='MU',version=1)
    store._members[('b','HEAD')]='w'
    observed=utc_now().isoformat()
    with store.connect(write=True) as db:
        db.execute("INSERT INTO collector_plan VALUES('p','w','g','{}')")
        db.execute("INSERT INTO collector_work VALUES('w','s','HEAD','p','{}',0,'{}')")
        db.execute('INSERT INTO input_seen VALUES(?,?)',('k',(utc_now()-timedelta(hours=49)).isoformat()))
        payload={'input_keys':['k'],'result':{'messages':[{'title':'x'}]}}
        prepared=store._prepare_capture(db,source,[binding],'HEAD',payload,observed,'run',[])
        assert prepared is not None
        store._insert_capture(db,prepared)
        assert db.execute("SELECT observed_at FROM input_seen WHERE input_key='k'").fetchone()[0]==observed
        assert store._prepare_capture(db,source,[binding],'HEAD',payload,observed,'run',[]) is None
    store.close()


async def test_initial_task_and_processing_clocks_survive_real_publication(tmp_path):
    from tests.test_content_enrichment_hub import _setup
    from tests.test_cross_source_live_dedup import capture,input_message,Extractor,drain
    from doxagent.message_bus_v2.live import LiveQueue
    repo,bus,_,_=_setup(tmp_path)
    bus.live_queue=LiveQueue(bus)
    pipeline=(repo,bus,Extractor())
    capture(pipeline,'finnhub_company_news',input_message(91231,'https://example.test/clock'))
    await drain(pipeline)
    with repo._connect() as db:
        article=db.execute('SELECT initial_task_at,initial_fetch_at,initial_result_at,processing_started_at FROM live_articles').fetchone()
        target=db.execute('SELECT processing_started_at,consumable_at FROM live_deliveries').fetchone()
    assert article[0] and article[1] and article[2]
    assert article[0]<=article[1]<=article[2]
    assert target[0]==article[3] and target[1]
    from doxagent.message_bus_v2.schema import utc_now
    with repo.transaction() as db:
        db.execute("UPDATE live_articles SET initial_task_at=NULL,initial_fetch_at=NULL,state='FETCH_DUE',work_kind='content_update',due_at=?,first_task_at=?",(utc_now().isoformat(),utc_now().isoformat()))
    assert await bus.live_queue._claim(limit=1)
    with repo._connect() as db:
        # An old unknown first-cycle clock must not become a new update's clock.
        assert tuple(db.execute('SELECT initial_task_at,initial_fetch_at FROM live_articles').fetchone())==(None,None)
    await bus.storage.close()
    repo.close()


def test_newsfile_upgrade_is_conditional_and_preserves_other_policy(tmp_path):
    from doxagent.site_strategy.repository import SiteStrategyRepository
    from doxagent.site_strategy.seeds import seed_specs
    from doxagent.site_strategy.execution_upgrade import newsfile_body_budget
    repo=SiteStrategyRepository(tmp_path/'site.db')
    try:
        spec=next(s for s in seed_specs() if s.site_id=='newsfile')
        body=spec.body.model_copy(update={'parameters':{**spec.body.parameters,'browser_timeout_seconds':15,'custom':'keep'}})
        original=repo.apply_strategy(spec.model_copy(update={'body':body}),expected_revision=None,actor='test',enabled=False)
        assert newsfile_body_budget(repo)['applied'] is False
        assert repo.get_strategy('newsfile').revision==original.revision
        with pytest.raises(ValueError,match='expected revision'):
            newsfile_body_budget(repo,expected_revision=original.revision+1,apply=True)
        assert newsfile_body_budget(repo,expected_revision=original.revision,apply=True)['applied']
        current=repo.get_strategy('newsfile')
        assert current.body.parameters['browser_timeout_seconds']==30
        assert current.body.parameters['custom']=='keep'
        assert not repo.get_head('newsfile').enabled
    finally:
        repo.close()


def test_explicit_schema_upgrades_are_idempotent_and_do_not_backfill(tmp_path):
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.execution_upgrade import install,CLOCKS
    from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
    from doxagent.message_bus_v2.collection_plane.maintenance_upgrade import install as indexes,INDEXES
    path=tmp_path/'bus.db'
    repo=MessageBusV2Repository(path)
    with repo._connect() as db:
        for table,fields in CLOCKS.items():
            for field in fields:
                db.execute('ALTER TABLE '+table+' DROP COLUMN '+field)
        db.execute('CREATE TABLE IF NOT EXISTS v2_backfill_checkpoint(table_name TEXT PRIMARY KEY,position INTEGER)')
        db.execute("INSERT OR REPLACE INTO v2_backfill_checkpoint VALUES('live_articles',123)")
    assert install(path)['missing_before']['live_articles']
    assert install(path,apply=True)['history_backfill'] is False
    assert not any(install(path)['missing_before'].values())
    with repo._connect() as db:
        assert db.execute("SELECT position FROM v2_backfill_checkpoint WHERE table_name='live_articles'").fetchone()[0]==123
    repo.close()
    path=tmp_path/'acq.db'
    store=AcquisitionStore(path,initialize=True)
    with store.connect(write=True) as db:
        for index in INDEXES:
            db.execute('DROP INDEX '+index)
    store.close()
    assert len(indexes(path)['missing_before'])==3
    assert indexes(path,apply=True)['applied']
    assert not indexes(path,apply=True)['applied']
