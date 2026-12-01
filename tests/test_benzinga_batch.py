import copy
from datetime import timedelta
from types import SimpleNamespace

from doxagent.message_bus_v2.adapters import BenzingaNewsAdapter
from doxagent.message_bus_v2.benzinga_batch import merge_row
from doxagent.settings import DoxAgentSettings
from tests.test_message_bus_v2_news_sources import _context


def row(i, now, stocks=('MU',)):
    return dict(id=i,title='Actual company news',body='Article body',url=f'https://benzinga.com/news/{i}',
                created=now.isoformat(),updated=now.isoformat(),stocks=[{'name':s} for s in stocks])


async def test_dual_branch_pages_25_items_and_filters_noise(tmp_path):
    context,repo=_context(tmp_path,'benzinga_news',{})
    context=context.model_copy(update={'query_plan':{'benzinga_tickers':['MU','SNOW']}})
    calls=[]
    adapter=BenzingaNewsAdapter(DoxAgentSettings(_env_file=None,benzinga_api_key='test'),None)
    async def get(ctx,url,params,**kwargs):
        kind='topics' if 'topics' in params else 'tickers'
        calls.append((kind,params['page'],params['pageSize']))
        if kind=='topics':
            return [row(100,ctx.requested_at-timedelta(seconds=1)),row(101,ctx.requested_at,('BE',))]
        return [row(i,ctx.requested_at-timedelta(seconds=2)) for i in range(25)] if params['page']==0 else [row(25,ctx.requested_at-timedelta(seconds=1))]
    adapter._json=get
    try:
        result=await adapter.poll(context)
        assert {m.external_id for m in result.messages}=={str(i) for i in range(26)}|{'100'}
        assert sorted(calls)==[('tickers',0,25),('tickers',1,25),('topics',0,25)]
        assert result.window_done and not result.failures
        assert set(result.next_checkpoint['branches'])=={'topics','tickers'}
    finally:repo.close()


async def test_successful_branch_commits_when_other_fails_and_failure_does_not_advance(tmp_path):
    context,repo=_context(tmp_path,'benzinga_news',{})
    saved=[]
    async def capture(messages,checkpoint,**kwargs):saved.append(copy.deepcopy(checkpoint))
    context=context.model_copy(update={'on_page':capture})
    adapter=BenzingaNewsAdapter(DoxAgentSettings(_env_file=None,benzinga_api_key='test'),None)
    async def get(ctx,url,params,**kwargs):
        if 'topics' in params:raise TimeoutError()
        return [row(1,context.requested_at-timedelta(seconds=1))]
    adapter._json=get
    try:
        result=await adapter.poll(context)
        assert saved and 'tickers' in saved[-1]['branches'] and 'topics' not in saved[-1]['branches']
        assert result.messages and result.failures and not result.window_done
    finally:repo.close()


def test_row_union_preserves_revision_and_secondary_stocks():
    from datetime import UTC,datetime
    now=datetime.now(UTC)
    older=row(1,now-timedelta(seconds=1),('MU',))
    newer=row(1,now,('SNOW',));newer['title']='Revised headline'
    merged=merge_row(newer,older)
    assert merged['title']=='Revised headline'
    assert {s['name'] for s in merged['stocks']}=={'MU','SNOW'}


async def test_collector_groups_five_and_only_delivers_stock_associations(tmp_path):
    from tests.test_message_collection_plane import setup_plane
    from doxagent.message_bus_v2.collection_plane.config import Configuration
    from doxagent.message_bus_v2.schema import RawMessageInput
    repo,bus,worker,_,store=setup_plane(tmp_path)
    original=worker.config_loader()
    source=repo.get_source('benzinga_news')
    template=next(iter(original.bindings.values()))
    tickers=['AAPL','BE','COIN','MU','SNOW','UAMY']
    bindings={t+':benzinga_news':template.model_copy(update={'binding_id':t+':benzinga_news',
        'ticker':t,'source_id':'benzinga_news','source_parameters':{}}) for t in tickers}
    cfg=Configuration(sources={'benzinga_news':source},bindings=bindings,realtime=True)
    worker.config_loader=lambda *a,**kw:cfg
    try:
        await worker.refresh(seeds=True)
        batches=list(worker.desired.values())
        assert sorted(len(x[1]) for x in batches)==[1,5]
        assert len(worker.states)==6
        target=next(x for x in batches if len(x[1])==5)
        msg=RawMessageInput(external_id='one',url='https://benzinga.com/news/one',
            title='Company update',raw_payload={'stocks':[{'name':'MU'}]})
        pages=[]
        worker.add_payload(pages,*target[:3],[msg],context_at:='2026-12-01T12:00:00+00:00','run',False)
        assert len(pages)==1
        assert [x['ticker'] for x in pages[0][0]['targets']]==['MU']
        generations={key:r['generation'] for key,r in worker.states.items()}
        await worker.refresh()
        assert generations=={key:r['generation'] for key,r in worker.states.items()}
    finally:store.close();repo.close()


def test_future_history_keeps_independent_raw_page_lengths_and_later_revision():
    import httpx
    from datetime import datetime,UTC
    from doxagent.cdecr_integration.historical_loader import BenzingaHistoricalNewsProvider
    now=datetime(2026,12,1,12,tzinfo=UTC);calls=[]
    def request(req):
        p=req.url.params;kind='topics' if 'topics' in p else 'tickers';page=int(p['page']);calls.append((kind,page,int(p['pageSize'])))
        if kind=='tickers':data=[row(100,now)]
        elif page==0:data=[row(i,now,('BE',)) for i in range(25)]
        else:data=[{**row(100,now+timedelta(seconds=1)),'title':'Revised company update'},row(101,now)]
        return httpx.Response(200,json=data)
    provider=BenzingaHistoricalNewsProvider(DoxAgentSettings(_env_file=None,benzinga_api_key='test'),
        client=httpx.Client(transport=httpx.MockTransport(request)),request_gap_seconds=0)
    try:
        messages=provider.fetch(ticker='MU',window_start=now,window_end=now)
        assert {x.provider_message_id for x in messages}=={'100','101'}
        assert messages[0].raw_payload['title']=='Revised company update'
        assert calls==[('tickers',0,25),('topics',0,25),('topics',1,25)]
        assert not provider.failed_slices
    finally:provider.close()
