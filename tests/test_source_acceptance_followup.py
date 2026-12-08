"""Focused business/concurrency checks; no external requests or model calls."""
import asyncio
import threading
import time
from types import SimpleNamespace as NS
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.live import LiveDeliveryWorker
from doxagent.message_bus_v2.schema import AcquisitionMode, RawMessageInput, DistributionPolicy, utc_now
from doxagent.message_bus_v2.storage_lane import StorageLane


def worker_for_race(monkeypatch, *, regex=True, model_score=.1, slow_regex=False):
    worker=LiveDeliveryWorker.__new__(LiveDeliveryWorker)
    worker.bus=NS(storage=StorageLane())
    worker._cpu_slots=asyncio.Semaphore(4);worker._positive_slots=asyncio.Semaphore(16)
    worker._prepare_lock=threading.RLock();worker._batch_extra_rules={}
    worker.decisions=set();worker.active_articles=set()
    decisions=[];published=asyncio.Event();model_started=asyncio.Event();model_cancelled=asyncio.Event()
    repo=NS(decision=lambda row,state,**kw:decisions.append((state,kw)) or True,
            decisions=lambda values:decisions.extend(values),prepare_publication=lambda *a:{},
            publish=lambda _:published.set())
    worker.repository=repo
    source=NS(source_id='fixture',acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
              distribution_policy=DistributionPolicy(jev_enabled=True),content_language='en',delivery_mode='production')
    binding=NS(enabled=True,extra_relevance=None)
    message=RawMessageInput(title='article',body='materials',url='https://example.test/article',raw_payload={})
    row=dict(article_key='article',ticker='MU',source_id='fixture',terms_revision=1,
             first_seen_at=utc_now().isoformat(),body_digest='body',decision_digest=None,
             raw_id=None,regex_result=None,jev_result=None)
    prepared=[(row,message,source,binding,(1,NS()))]
    worker._prepare_batch=lambda _:prepared
    def match(items):
        if slow_regex:time.sleep(.15)
        for value in items:value[0]['_regex_match']=regex
    worker._match_article=match
    async def infer(message, definitions, *, on_positive=None, should_skip=None):
        model_started.set()
        try:
            if model_score >= .5:
                await on_positive('MU',model_score,1)
                return {'MU':model_score},{'MU':1},{}
            await asyncio.sleep(10)
            return {'MU':model_score},{'MU':1},{}
        except asyncio.CancelledError:
            model_cancelled.set();raise
    worker.classifier=NS(_jev=infer)
    return worker,row,published,model_started,model_cancelled,decisions


async def finish(worker):
    for task in worker.decisions:
        if not task.done():task.cancel()
    await asyncio.gather(*worker.decisions,return_exceptions=True)
    await worker.bus.storage.close()


async def test_regex_positive_publishes_and_cancels_unneeded_model(monkeypatch):
    w,row,pub,started,cancelled,decisions=worker_for_race(monkeypatch)
    try:
        await w._process_article([row])
        await asyncio.wait_for(pub.wait(),.5)
        await asyncio.wait_for(cancelled.wait(),.5)
        assert started.is_set() and row['_positive_regex']
        assert not any(d[0]=='IRRELEVANT' for d in decisions)
    finally:await finish(w)


async def test_model_positive_does_not_wait_for_regex_cpu(monkeypatch):
    w,row,pub,started,cancelled,decisions=worker_for_race(monkeypatch,regex=False,model_score=.8,slow_regex=True)
    task=asyncio.create_task(w._process_article([row]))
    try:
        await asyncio.wait_for(pub.wait(),.1)
        assert not task.done() and row['_extra_model_score']==.8
        await task
        await asyncio.gather(*w.decisions)
        assert not any(d[0]=='IRRELEVANT' for d in decisions)
    finally:
        await task;await finish(w)


async def test_known_cas_race_keeps_model_score_and_short_due(monkeypatch):
    w,row,pub,_,_,decisions=worker_for_race(monkeypatch)
    w.repository.publish=lambda _:False
    row['_extra_model_score']=.8
    source=w._prepare_batch([])[0][2];binding=w._prepare_batch([])[0][3];message=w._prepare_batch([])[0][1]
    try:
        await w.publish(row,source,binding,message)
        state,kwargs=decisions[-1]
        assert state=='PENDING' and kwargs['score']==.8
        from datetime import datetime
        assert 0 < (datetime.fromisoformat(kwargs['retry_at'])-utc_now()).total_seconds()<.1
    finally:await finish(w)


async def test_cpu_saturation_does_not_occupy_prepare_slots():
    lane=StorageLane();release=threading.Event();started=threading.Event()
    def cpu():started.set();release.wait(2)
    task=asyncio.create_task(lane.cpu(cpu))
    try:
        await asyncio.to_thread(started.wait,1)
        assert await asyncio.wait_for(lane.prepare(lambda:'capture-ready'),.2)=='capture-ready'
    finally:
        release.set();await task;await lane.close()


async def test_crawler_explicit_capacity_not_shrunk_by_low_expected_rate():
    from doxagent.site_strategy.budget import JointBudget
    from doxagent.site_strategy.schema import SitePurpose
    budget=JointBudget(max_concurrency=8)
    common=dict(site_key='site',site_max_concurrency=8,identity_max_concurrency=4,
        site_min_interval_ms=0,identity_min_interval_ms=0,timeout_seconds=.2,expected_rate=.001)
    async with budget.permit(SitePurpose.CRAWLER,identity_id='i',**common):
        async with budget.permit(SitePurpose.CRAWLER,identity_id='i',**common):
            assert budget._site_active['site']==2
    assert budget._active==0


def test_unmodified_public_http_exit_uses_earliest_permitted_opportunity(monkeypatch):
    from doxagent.message_bus_v2 import barrons_listing as module
    from doxagent.message_bus_v2 import publisher_http
    costs={'busy':3,'idle':0,'cooling':0}
    monkeypatch.setattr(module,'_exit_limiter',lambda a,c,r:r)
    monkeypatch.setattr(publisher_http,'admission_delay',lambda limiter:costs[limiter])
    assert module.available_exit(None,None,['busy','idle'])=='idle'


async def test_model_batches_publish_answers_before_sibling_batch_completes():
    import httpx
    from doxagent.message_bus_v2.jev import BailianDecisionClient
    from tests.test_message_bus_monitoring_terms import _terms
    answer_seen=asyncio.Event();release=asyncio.Event()
    async def response(request):
        import json
        questions=json.loads(request.content)['questions']
        if 'T16' in questions:await release.wait()
        return httpx.Response(200,json={'answers':{t:{'type':'noul','noul':.8} for t in questions}})
    client=httpx.AsyncClient(transport=httpx.MockTransport(response))
    judge=BailianDecisionClient('fixture',client=client)
    async def answered(values):
        if 'T0' in values:answer_seen.set()
    message=RawMessageInput(title='news',url='https://example.test/a',raw_payload={})
    task=asyncio.create_task(judge.classify_incremental(message,{f'T{i}':_terms() for i in range(17)},answered))
    try:
        await asyncio.wait_for(answer_seen.wait(),.5)
        assert not task.done()
        release.set();assert len(await task)==17
    finally:
        release.set();await asyncio.gather(task,return_exceptions=True);await client.aclose()


async def test_real_live_regex_publication_does_not_wait_or_duplicate_model(tmp_path):
    from tests.test_content_enrichment_hub import _setup
    from tests.test_cross_source_live_dedup import capture,input_message,Extractor
    from tests.test_message_bus_monitoring_terms import _terms
    from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    repo,bus,source,binding=_setup(tmp_path)
    repo.save_source(source.model_copy(update={'acquisition_mode':AcquisitionMode.BY_DISTRIBUTION,
        'distribution_policy':DistributionPolicy(jev_enabled=True),'advanced_dedup_enabled':False}))
    MonitoringTermsService(repo).apply(_terms(),actor='test')
    bus.live_queue=LiveQueue(bus);extractor=Extractor();pipeline=(repo,bus,extractor)
    capture(pipeline,source.source_id,input_message(5001,'https://example.test/joint'))
    hub=ContentEnrichmentHub(repo,bus,extractor=extractor)
    await hub.run_once()
    started=asyncio.Event();cancelled=asyncio.Event()
    class Judge:
        async def classify(self,*args):
            started.set()
            try:await asyncio.sleep(10)
            except asyncio.CancelledError:cancelled.set();raise
    worker=LiveDeliveryWorker(bus,jev=Judge())
    try:
        await asyncio.wait_for(worker.run_available(),2)
        await asyncio.wait_for(cancelled.wait(),1)
        with repo._connect() as db:
            assert db.execute('SELECT count(*) FROM stream_items').fetchone()[0]==1
        await worker.run_available()
        with repo._connect() as db:
            assert db.execute('SELECT count(*) FROM stream_items').fetchone()[0]==1
    finally:
        await worker.close();await hub.close();repo.close()


def test_optional_diagnostic_deadline_cannot_block_business(monkeypatch):
    from doxagent.message_bus_v2.storage_lane import acceptance_active
    monkeypatch.setenv('DOXAGENT_SOURCE_ACCEPTANCE_UNTIL','invalid')
    assert acceptance_active() is False


async def test_optional_origin_fetch_failure_allows_normal_navigation():
    from doxagent.site_strategy.origin_listing import fetch
    class Page:
        url = 'https://example.test/old-list'
        async def evaluate(self, *args):
            raise RuntimeError('temporary browser fetch failure')
    assert await fetch(Page(), 'https://example.test/new-list', budget_ms=50, max_bytes=100) is None


async def test_optional_origin_fetch_does_not_swallow_cancellation():
    from doxagent.site_strategy.origin_listing import fetch
    class Page:
        url = 'https://example.test/old-list'
        async def evaluate(self, *args):
            raise asyncio.CancelledError
    import pytest
    with pytest.raises(asyncio.CancelledError):
        await fetch(Page(), 'https://example.test/new-list', budget_ms=50, max_bytes=100)
