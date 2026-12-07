import json
import asyncio
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from doxagent.message_bus_v2.barrons_listing import ordered_routes
from doxagent.message_bus_v2.collection_plane.worker import recovery_checkpoint
from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
from doxagent.message_bus_v2.industry_sources import IndustryListingAdapter
from doxagent.message_bus_v2.manifests import initial_sources
from doxagent.message_bus_v2.schema import PollContext, TickerSourceBinding

ROUTES=['jp-standard-6', 'sg-standard-1', 'de-standard-1']


@asynccontextmanager
async def permit():
    yield


def context(*, now=None, checkpoint=None, ticker='CEG'):
    source=next(s for s in initial_sources() if s.source_id=='barrons_ticker_news')
    binding=TickerSourceBinding(ticker=ticker,source_id=source.source_id,binding_id=ticker+':'+source.source_id)
    return PollContext(ticker=ticker,source=source,binding=binding,
        requested_at=now or datetime(2026,12,7,tzinfo=UTC),request_permit=permit,
        checkpoint=checkpoint or {},query_plan={'barrons_route':ROUTES[0], 'barrons_routes':ROUTES})


class Session:
    def __init__(self, status=403, retry_after=None):
        self.status=status; self.calls=[]; self.retry_after=retry_after

    async def request(self, method, url, **kw):
        channel=parse_qs(urlsplit(url).query)['channel'][0]
        self.calls.append((channel,kw['proxy']))
        status=self.status if kw['proxy']==HTTP_EGRESSES[ROUTES[0]] else 200
        return SimpleNamespace(status_code=status, headers={'retry-after':self.retry_after},
            text=json.dumps({'blocks':[{'$type':'News.MoreHeadlinesCard','contentSource':'ChartingSymbol','contentFeed':channel,'count':0}]}))

    async def close(self):
        pass


async def test_denied_exit_switches_next_poll_without_chrome_or_retry_burst():
    async def browser(*a,**kw):
        raise AssertionError('denied HTTP exit must not consume Chrome')
    adapter=IndustryListingAdapter(SimpleNamespace(get=browser),'barrons')
    session=adapter._public_session=Session()
    try:
        first=await adapter.poll(context())
        assert len(session.calls)==3 and len(first.failures)==1
        assert first.acquisition_metadata['barrons_observation']['browser_attempted']==0
        # The lean bridge must retain cooldown even when every channel failed.
        retained=recovery_checkpoint({},first.next_checkpoint)
        assert retained['barrons_ticker_routes'][ROUTES[0]]['retry_at']>context().requested_at.timestamp()
        second=await adapter.poll(context(now=context().requested_at+timedelta(seconds=20),checkpoint=retained))
        assert not second.failures and second.window_done
        assert len(session.calls)==6
        assert all(proxy!=HTTP_EGRESSES[ROUTES[0]] for _,proxy in session.calls[3:])
        session.status=200
        third=await adapter.poll(context(now=context().requested_at+timedelta(seconds=301),checkpoint=second.next_checkpoint))
        assert not third.failures
        # Recovery returns one native channel to this exit, not all three.
        assert [proxy for _,proxy in session.calls[6:]].count(HTTP_EGRESSES[ROUTES[0]])==1
        assert len(set(proxy for _,proxy in session.calls[6:]))==3
    finally:
        await adapter.close()


async def test_restart_retains_retry_after_and_all_cooled_exits_send_nothing():
    adapter=IndustryListingAdapter(None,'barrons'); session=adapter._public_session=Session(429,'900')
    try:
        first=await adapter.poll(context())
        until=first.next_checkpoint['barrons_ticker_routes'][ROUTES[0]]['retry_at']
        assert until==context().requested_at.timestamp()+900
        # A new adapter has no in-memory state; persisted checkpoint is sufficient.
        other=IndustryListingAdapter(None,'barrons'); other._public_session=session
        cp={'barrons_ticker_routes':{r:{'retry_at':until} for r in ROUTES}}
        result=await other.poll(context(checkpoint=cp))
        assert len(session.calls)==3 and len(result.failures)==3
        assert result.acquisition_metadata['barrons_observation']['http_completed']==0
        await other.close()
    finally:
        await adapter.close()


def test_route_assignment_is_independent_of_roster_and_input_order():
    before={t:ordered_routes(t,ROUTES)[0] for t in ['CEG','SECZ','USAR']}
    after={t:ordered_routes(t,list(reversed(ROUTES)))[0] for t in ['ASTS','CEG','SECZ','USAR','ZZZZ']}
    assert all(after[t]==route for t,route in before.items())
    assert ordered_routes('ceg',ROUTES)==ordered_routes('CEG',ROUTES)


async def test_one_ticker_refusal_does_not_cool_other_tickers_on_same_exit():
    adapter=IndustryListingAdapter(None,'barrons');session=adapter._public_session=Session()
    try:
        first=await adapter.poll(context(ticker='CEG'))
        assert first.failures
        session.status=200
        second=await adapter.poll(context(ticker='SECZ'))
        assert not second.failures
        assert len(set(proxy for _,proxy in session.calls[3:]))==3
        assert len(session.calls)==6
    finally:await adapter.close()


async def test_joint_admission_spaces_each_exit_and_preserves_source_capacity():
    from doxagent.message_bus_v2.scheduler import SchedulerGroupLimiter
    from doxagent.message_bus_v2.schema import SchedulerConstraints
    parent=SchedulerGroupLimiter(SchedulerConstraints(max_concurrency=4))
    adapter=IndustryListingAdapter(None,'barrons');session=Session(200);stamps=[]
    original=session.request
    async def send(method,url,**kw):
        stamps.append((kw['proxy'],time.monotonic()))
        return await original(method,url,**kw)
    session.request=send;adapter._public_session=session
    try:
        ctx=context().model_copy(update={'request_permit':parent.permit})
        results=await asyncio.gather(adapter.poll(ctx),adapter.poll(ctx.model_copy(update={'ticker':'GPCR'})))
        assert all(not r.failures for r in results)
        assert len(stamps)==6
        for route in ROUTES:
            sent=[at for proxy,at in stamps if proxy==HTTP_EGRESSES[route]]
            assert len(sent)==2 and sent[1]-sent[0]>=.95
        assert parent._semaphore._value==4
    finally:await adapter.close()


def test_three_channels_balance_current_cohort_without_roster_dependent_assignment():
    from collections import Counter
    tickers='BE CEG COHR INTC MU NBIS ONDS RKLB SNOW IONQ COIN SECZ UAMY USAR ALM GPCR KOD ACHR QUBT'.split()
    counts=Counter(route for t in tickers for route in ordered_routes(t,ROUTES))
    assert set(counts.values())=={len(tickers)}
