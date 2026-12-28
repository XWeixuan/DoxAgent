import asyncio,json,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from doxagent.content_enrichment.quality import inspect_html,choose_candidate
from tests.test_content_enrichment_pipeline import BODY,TITLE
from tests.test_site_maintenance_recovery import setup

URL='https://www.investing.com/news/pro/story-123'
def article(body=BODY):
 return '<h1>'+TITLE+'</h1><div id="article">'+''.join('<p>'+p+'</p>' for p in body.split('\n\n'))+'</div>'
def select(raw):
 return choose_candidate(inspect_html(raw,URL,TITLE,strategy_parameters={'body_xpath':['//*[@id="articleTitle"]/../..']}),TITLE)

def test_investing_disclosure_and_title_wrappers_never_become_full(monkeypatch):
 import doxagent.content_enrichment.quality as q
 monkeypatch.setattr(q,'_default_extractor',lambda:lambda raw:'Risk Disclosure. '+BODY)
 raw='<div><div><h1 id="articleTitle">'+TITLE+'</h1></div></div><footer>Risk Disclosure. '+BODY+'</footer>'
 assert select(raw)[0] is None
 assert select(raw+'<div id="article-paywall"></div>')[2]=='subscription_required'
 assert select(article())[0].text==BODY
 assert select(article('A short complete authorized announcement. '*4))[1]=='SHORT_FULL'
 assert select(article()+'<p id="article-paywall"></p>')[1]=='FULL'

def test_investing_related_schema_cannot_fill_missing_article():
 raw='<h1>'+TITLE+'</h1><script type="application/ld+json">'+json.dumps(
  {'@type':'NewsArticle','headline':'Other publisher news','articleBody':BODY})+'</script>'
 assert select(raw)[0] is None
 raw='<h1>'+TITLE+'</h1><script type="application/ld+json">'+json.dumps(
  {'@type':'NewsArticle','headline':TITLE,'articleBody':BODY})+'</script>'
 assert select(raw)[1]=='FULL'

async def test_native_investing_stops_on_proven_wall_without_twelve_second_wait():
 from doxagent.site_strategy.investing_document import capture_document
 calls=[]
 class CDP:
  async def send(self,method,params,**kw):
   calls.append(method)
   if method=='Target.attachToTarget':return {'sessionId':'s'}
   if method=='DOM.getDocument':return {'root':{'nodeId':1,'documentURL':URL}}
   if method=='DOM.getOuterHTML':return {'outerHTML':'<h1>'+TITLE+'</h1><div id="article-paywall"></div>'}
   return {}
 t=time.monotonic()
 raw,_=await capture_document(CDP(),'target',URL,timeout=20)
 assert time.monotonic()-t<1
 assert calls.count('DOM.getOuterHTML')==1 and select(raw)[2]=='subscription_required'

async def test_invalid_newest_anchor_does_not_discard_valid_idle_page():
 from doxagent.site_strategy.fetch_anchors import FetchAnchor,FetchAnchors
 pool=FetchAnchors()
 identity=SimpleNamespace(identity_id='i',revision=1,access=SimpleNamespace(max_concurrency=2))
 egress=SimpleNamespace(egress_id='e')
 anchors=[]
 for closed in [False,True]:
  a=FetchAnchor(SimpleNamespace(__aexit__=AsyncMock()),SimpleNamespace(is_closed=lambda c=closed:c),
   SimpleNamespace(blocked=False,close=AsyncMock()),None,1,'e',time.monotonic(),purpose='BODY')
  pool.put(identity,a,freeze=False);anchors.append(a)
 try:
  assert await pool.take(identity,egress,purpose='BODY') is anchors[0]
  anchors[1].lease.__aexit__.assert_awaited_once()
 finally:
  await pool._close(anchors[0]);await pool.close()

async def test_admission_retry_preserves_known_pacing_and_removes_waiter():
 from doxagent.site_strategy.budget import JointBudget,AdmissionDeferred
 from doxagent.site_strategy.schema import SitePurpose
 b=JointBudget(max_concurrency=1)
 b._identity_next['i']=time.monotonic()+10
 args=dict(site_key='s',identity_id='i',site_max_concurrency=1,identity_max_concurrency=1,
  site_min_interval_ms=0,identity_min_interval_ms=0,timeout_seconds=3)
 with pytest.raises(AdmissionDeferred) as e:
  async with b.permit(SitePurpose.BODY,task_key='waiting',**args):pass
 assert 4<=e.value.retry_seconds<=5 and not b._waiters
 assert b._active==0

@pytest.mark.parametrize('same_epoch',[False,True])
def test_single_article_entitlement_does_not_destroy_verified_subscription(setup,same_epoch):
 from doxagent.site_strategy.schema import SiteIdentityAuth,AuthState
 from doxagent.site_strategy.verification import VerificationReport
 repo,service,store,scope,task,target=setup
 runtime=repo.get_identity_runtime(task.identity_id)
 repo.save_site_identity_auth(SiteIdentityAuth(site_id=scope.owner_site_id,identity_id=task.identity_id,
  auth_state=AuthState.VALID,observed_session_revision=runtime.session_revision if same_epoch else runtime.session_revision+1))
 store.commit_verification(scope,task.identity_id,
  VerificationReport(challenge='CLEARED',body='ENTITLEMENT_MISSING',authentication='ENTITLEMENT_MISSING',reason='subscription_required'))
 auth=repo.get_site_identity_auth(scope.owner_site_id,task.identity_id)
 assert auth.auth_state is (AuthState.VALID if same_epoch else AuthState.ENTITLEMENT_MISSING)
 assert auth.last_check_result=='ENTITLEMENT_MISSING'

def test_live_renew_preserves_round_budget_and_rejects_old_claim(tmp_path):
 from tests.test_content_enrichment_hub import _setup
 from doxagent.message_bus_v2.live_repository import LiveRepository
 from datetime import datetime,UTC
 repo,*_=_setup(tmp_path)
 live=LiveRepository(repo);live.install();at=datetime.now(UTC).isoformat()
 with repo.transaction() as db:
  db.execute("INSERT INTO live_articles(article_key,source_id,url,publisher,material_hint,first_seen_at,input_ref,state,due_at,work_kind,claim_token,fetch_round,execution_spent_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
   ('a','news','https://fixture.invalid/a','fixture','a',at,'{}','FETCHING',at,'new_article','new',2,5000))
 live.renew('a','new',execution_spent_ms=6000,budget_checkpoint={'stage':'browser'},fetch_round=3)
 live.renew('a','new',execution_spent_ms=1000,fetch_round=1)
 with repo._connect() as db:
  assert tuple(db.execute('select fetch_round,execution_spent_ms from live_articles where article_key=?',('a',)).fetchone())==(3,6000)
 with pytest.raises(RuntimeError,match='enrichment_lease_lost'):live.renew('a','old',fetch_round=4)


@pytest.mark.parametrize('site,base', [('newsfile','https://www.newsfilecorp.com/release/'),
                                     ('prnewswire','https://www.prnewswire.com/news-releases/')])
async def test_real_browser_reuses_verified_body_after_native_202_navigation(tmp_path,monkeypatch,site,base):
 from playwright.async_api import async_playwright
 from doxagent.site_strategy.repository import SiteStrategyRepository
 from doxagent.site_strategy.service import SiteStrategyService
 from doxagent.site_strategy.seeds import bootstrap_seed
 from doxagent.site_strategy.schema import AccessRequest
 async with async_playwright() as pw:
  if not Path(pw.chromium.executable_path).exists():pytest.skip('local Chromium unavailable')
 repo=SiteStrategyRepository(tmp_path/'site.db')
 service=SiteStrategyService(repo,profile_root=tmp_path/'profiles')
 bootstrap_seed(repo,service)
 identity=repo.get_identity(site+'-1')
 egress=repo.get_egress(identity.egress_id)
 counts={};leases=[]
 original=service.runtime.browser_runtimes.page
 async def route(r):
  u=r.request.url;counts[u]=counts.get(u,0)+1
  if site=='newsfile' and u.endswith('/first') and counts[u]==1:
   await r.fulfill(status=202,content_type='text/html',body='<script>setTimeout(()=>location.reload(),50)</script><title>Checking</title>')
  else:
   # Different news bodies expose old-page reuse errors.
   text=BODY if u.endswith('/first') else BODY.replace('company','enterprise')
   tag='article id="release"' if site=='newsfile' else 'section class="release-body"'
   close='article' if site=='newsfile' else 'section'
   await r.fulfill(status=200,content_type='text/html',body='<h1>'+TITLE+'</h1><'+tag+'><p>'+text+'</p></'+close+'>')
 async def page(*args,**kwargs):
  lease=await original(*args,**kwargs);leases.append(lease)
  await lease.page.route('**/*',route);return lease
 monkeypatch.setattr(service.runtime.browser_runtimes,'page',page)
 monkeypatch.setattr('doxagent.site_strategy.runtime.public_url',AsyncMock())
 try:
  for i,suffix in enumerate(['first','second']):
   url=base+suffix
   response=await service.runtime._browser(AccessRequest(operation_id=suffix,url=url,purpose='BODY',mode='BROWSER'),
    service.resolve(url),identity,egress)
   assert response.status_code==200
   assert response.stage_timings['fetch_anchor_reused']==i
   assert response.stage_timings['body_page_retained']==1
   if suffix=='second':assert 'enterprise' in response.body
   if site=='newsfile' and suffix=='first':
    assert response.stage_timings['request_0_status_code']==202
    assert response.stage_timings['request_1_status_code']==200
  assert len(leases)==1
 finally:
  await service.runtime.fetch_anchors.close()
  await service.runtime.close();repo.close()

def test_wire_navigation_shell_and_absolute_continue_link(monkeypatch):
 import doxagent.content_enrichment.quality as q
 url='https://www.prnewswire.com/news-releases/story-123.html'
 monkeypatch.setattr(q,'_default_extractor',lambda:lambda raw:BODY)
 assert choose_candidate(q.inspect_html('<header>'+BODY+'</header>',url,''),'')[0] is None
 raw='<h1>'+TITLE+'</h1><section class="release-body"><p>'+BODY+'</p><a href="'+url+'#continue-jump">Continue Reading</a><p id="continue-jump">Final closing paragraph.</p></section>'
 c,outcome,_=choose_candidate(q.inspect_html(raw,url,TITLE),TITLE)
 assert outcome=='FULL' and c.text.endswith('Final closing paragraph.')
 raw=raw.replace(url+'#continue-jump','https://other.example/missing#continue-jump')
 assert choose_candidate(q.inspect_html(raw,url,TITLE),TITLE)[0] is None
