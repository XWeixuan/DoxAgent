import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
import time

import httpx
import pytest

from doxagent.message_bus_v2.adapters import FinnhubCompanyNewsAdapter
from doxagent.message_bus_v2.manifests import initial_sources
from doxagent.message_bus_v2.schema import PollContext,TickerSourceBinding,utc_now


@asynccontextmanager
async def permit():yield


def context(ticker='INTC'):
    source=next(s for s in initial_sources()if s.source_id=='finnhub_company_news')
    return PollContext(source=source,ticker=ticker,requested_at=utc_now(),request_permit=permit,
        binding=TickerSourceBinding(binding_id=ticker+':'+source.source_id,ticker=ticker,source_id=source.source_id))


async def test_account_429_honors_reset_and_retry_after_for_other_tickers():
    calls=[];reset=int(time.time())+120
    def handle(request):
        calls.append(request)
        return httpx.Response(429,headers={'X-Ratelimit-Reset':str(reset),'X-Ratelimit-Limit':'60','Retry-After':'180'})
    settings=SimpleNamespace(finnhub_api_key='unit-test',finnhub_base_url='https://finnhub.invalid/api/v1')
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle))as client:
        adapter=FinnhubCompanyNewsAdapter(settings,client)
        first=await adapter.poll(context())
        assert first.failures[0].error_code=='HTTP_RATE_LIMIT'
        assert first.site_access_retry_not_before>utc_now()+timedelta(seconds=175)
        second=await adapter.poll(context('MU'))
        assert second.site_access_deferred and len(calls)==1
        assert second.site_access_retry_not_before==first.site_access_retry_not_before
        assert not second.failures  # no request, no added provider failure


async def test_non_rate_http_errors_keep_original_classification():
    settings=SimpleNamespace(finnhub_api_key='unit-test',finnhub_base_url='https://finnhub.invalid/api/v1')
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(403)))as client:
        with pytest.raises(httpx.HTTPStatusError):
            await FinnhubCompanyNewsAdapter(settings,client).poll(context())


async def test_capacity_profile_keeps_finnhub_account_pacing_and_http_parallelism(monkeypatch):
    from doxagent.message_bus_v2.scheduler import GlobalPollScheduler
    from doxagent.message_bus_v2 import execution_capacity
    monkeypatch.setattr(execution_capacity,'ENABLED',True)
    source=context().source
    owner=object.__new__(GlobalPollScheduler)
    owner._limiters={};owner._source_demand={source.source_id:2};owner._group_state_cache={}
    owner._clock=time.monotonic;owner._sleep=asyncio.sleep
    owner._request_starts={};owner._wake=asyncio.Event()
    limiter=owner._limiter(source)
    assert limiter.constraints.minimum_request_gap_seconds>=1
    assert limiter.constraints.max_concurrency>=4
