import asyncio,json
from contextlib import asynccontextmanager
from datetime import UTC,datetime
from types import SimpleNamespace
from dataclasses import replace
import httpx,pytest
from doxagent.message_bus_v2.sec_edgar.http import SecHttp

@pytest.mark.asyncio
async def test_outer_deadline_cancellation_retires_owned_generation_preserves_rate(tmp_path,monkeypatch):
 monkeypatch.setenv('SEC_USER_AGENT','DoxAgent ops@doxagent.test');entered=asyncio.Event()
 async def stalled(request):entered.set();await asyncio.Event().wait()
 old=httpx.AsyncClient(transport=httpx.MockTransport(stalled));new=httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,content=b'{}')));clients=iter([old,new]);monkeypatch.setattr(SecHttp,'_new_client',lambda self:next(clients));reader=SecHttp(rate_root=tmp_path)
 try:
  task=asyncio.create_task(reader.get('https://data.sec.gov/submissions/CIK0000320193.json'));await entered.wait();at=json.loads((tmp_path/'rate.json').read_text())['discovery'];task.cancel()
  with pytest.raises(asyncio.CancelledError):await task
  assert reader.client is None and reader.slots._value==4
  assert (await reader.get('https://data.sec.gov/submissions/CIK0000320193.json'))[0]==200
  assert json.loads((tmp_path/'rate.json').read_text())['discovery']>=at+1/9-1e-5
 finally:await reader.close()

def test_ft_video_is_explicit_non_text_but_unknown_article_still_partial():
 from doxagent.message_bus_v2.premium_publishers import parse_feed
 def feed(path):return '<rss><channel><item><title>News</title><link>https://www.ft.com/'+path+'</link></item><item><title>Article</title><link>https://www.ft.com/content/7a7b7097-f413-4f35-9a29-b0aaf9d6e015</link></item></channel></rss>'
 diag={};rows=parse_feed('financial_times_massive',feed('video/bf1bf4f1-4228-4f59-a774-5e2f24171f70'),datetime.now(UTC),diagnostics=diag)
 assert len(rows)==1 and diag['non_article_entries'][0]['kind']=='video' and not diag.get('invalid_entries')
 diag={};parse_feed('financial_times_massive',feed('unknown/story'),datetime.now(UTC),diagnostics=diag);assert diag['invalid_entries']

def test_fr_closed_session_empty_shape_is_accepted_but_malformed_is_rejected():
 from doxagent.message_bus_v2.public_listing import RECIPES,parse_listing
 from doxagent.message_bus_v2.technology_sources import source_specs
 r=RECIPES['federal_register_transport'][0];spec=source_specs()['federal_register_transport']
 assert parse_listing(r,spec,json.dumps({'count':0,'meta':{'pil_unavailability_message':'Unavailable until 8:45 ET'}}),datetime.now(UTC))==[]
 for data in [{'count':1,'meta':{'pil_unavailability_message':'closed'}},{'count':0},{'error':'unavailable'}]:
  with pytest.raises(ValueError):parse_listing(r,spec,json.dumps(data),datetime.now(UTC))

@pytest.mark.asyncio
async def test_urllib_real_timing_branch_runs_without_network(monkeypatch):
 from doxagent.message_bus_v2.technology_sources import TechnologyHttp,source_specs
 from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
 monkeypatch.setattr(PublicHttp,'_stdlib_read',lambda *a,**kw:SimpleNamespace(status=200,url=a[0],body='<html>News</html>',headers={}))
 http=TechnologyHttp()
 try:
  c=await http.fetch('https://www.cms.gov/newsroom',replace(source_specs()['cms_newsroom'],transport='urllib'));assert c.status==200 and c.latency_ms>=0
 finally:await http.close()

@pytest.mark.asyncio
async def test_curl_post_send_no_response_two_timeouts_retire_but_short_cancel_does_not(monkeypatch):
 from doxagent.message_bus_v2 import publisher_http as mod
 async def failed(self,**kw):
  lease=mod._LEASE.get();lease.update(sent_at='sent',curl=object(),released=True)
  raise TimeoutError('response stalled')
 monkeypatch.setattr(mod.AsyncSession,'_request_once',failed)
 session=mod.PublisherSession()
 try:
  for elapsed,expected in [(1,False),(8,False),(8,True)]:
   times=iter([0,elapsed])
   with monkeypatch.context() as scoped:
    scoped.setattr(mod.time,'monotonic',lambda:next(times))
    with pytest.raises(TimeoutError):await session._request_once(method='GET',url='https://example.org/',timeout=8)
   assert session.broken is expected
 finally:await session.close()

@pytest.mark.asyncio
async def test_store_waiters_do_not_consume_dns_executor_threads():
 from concurrent.futures import ThreadPoolExecutor
 import threading
 from doxagent.message_bus_v2.collection_plane.worker import Collector
 loop=asyncio.get_running_loop();pool=ThreadPoolExecutor(max_workers=2);previous=loop._default_executor;loop.set_default_executor(pool)
 from doxagent.message_bus_v2.storage_lane import StorageLane
 owner=object.__new__(Collector);owner._storage=StorageLane(log_slow=False);entered=threading.Event();release=threading.Event()
 def slow():entered.set();release.wait(3)
 jobs=[asyncio.create_task(owner.persist(slow))for _ in range(8)]
 try:
  while not entered.is_set():await asyncio.sleep(.001)
  assert await asyncio.wait_for(asyncio.to_thread(lambda:'DNS can run'),.25)=='DNS can run'
 finally:
  release.set();await asyncio.gather(*jobs);await owner._storage.close();loop._default_executor=previous;pool.shutdown(wait=True)

@pytest.mark.asyncio
async def test_persistence_cancellation_keeps_admission_until_thread_finishes():
 import threading
 from doxagent.message_bus_v2.collection_plane.worker import Collector
 from doxagent.message_bus_v2.storage_lane import StorageLane
 owner=object.__new__(Collector);owner._storage=StorageLane(log_slow=False);entered=threading.Event();release=threading.Event()
 def commit():entered.set();release.wait(2)
 task=asyncio.create_task(owner.persist(commit))
 while not entered.is_set():await asyncio.sleep(.001)
 task.cancel();following=asyncio.create_task(owner.persist(lambda:'after commit'))
 await asyncio.sleep(.01);assert not task.done() and not following.done()
 release.set()
 with pytest.raises(asyncio.CancelledError):await task
 assert await following=='after commit'
 await owner._storage.close()

def test_health_flush_survives_brief_existing_writer_contention(tmp_path):
 import threading,json,time
 from doxagent.message_bus_v2.collection_plane.lean_store import AcquisitionStore
 store=AcquisitionStore(tmp_path/'acquisition.db',initialize=True)
 with store.connect(write=True)as d:d.execute("INSERT INTO collector_work(work_id,source_id,unit,plan_id,state_json)VALUES('work','source','HEAD','plan','{}')")
 store._observations['work']={'status':'succeeded'};entered=threading.Event()
 def held_writer():
  with store._writer:entered.set();time.sleep(.03)
 thread=threading.Thread(target=held_writer);thread.start();entered.wait()
 try:
  store.flush()
  with store.connect()as d:assert json.loads(d.execute("SELECT health_json FROM collector_work WHERE work_id='work'").fetchone()[0])['status']=='succeeded'
 finally:thread.join();store.close()
