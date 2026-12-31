from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from doxagent.message_bus_v2.sec_edgar.latest import LatestFilings, rejected_recovery_page
from doxagent.message_bus_v2.premium_publishers import parse_feed, ft_non_article_kind
from doxagent.message_bus_v2.news_adapters import GoogleNewsSearchRssAdapter
from doxagent.settings import DoxAgentSettings
from tests.test_sec_latest import ctx
from tests.test_premium_publishers import read, NOW

INVALID = b'<html><title>Latest EDGAR Filings</title><body><p>Invalid parameter</p></body></html>'


@pytest.mark.parametrize('channel', ['html', 'atom'])
async def test_sec_rejected_old_offset_rebases_head_but_does_not_claim_history_complete(channel):
    from doxagent.message_bus_v2.poll_trace import REQUESTS
    payload = (Path(__file__).parent/'fixtures/sec_latest'/('current.html' if channel=='html' else 'current.atom')).read_bytes()
    calls=[]
    async def get(url, **kw):
        start=int(parse_qs(urlsplit(url).query).get('start',['0'])[0]);calls.append(start)
        events.append({'physical_request_id':str(start),'role':'listing','proof_basis':'TRANSPORT_SEND',
                       'status_code':200,'response_received_at':'2026-12-30T12:00:00+00:00'})
        return 200, {}, INVALID if start==5100 else payload
    worker=LatestFilings(SimpleNamespace());worker._http=SimpleNamespace(get=get)
    context=ctx({'initialized':True,'head_keys':['old-anchor'],'recovery_offset':5000}).model_copy(update={'acquisition_unit':'LATEST:'+channel,'bindings':[]})
    events=[];token=REQUESTS.set(events)
    try:result=await worker.poll(context)
    finally:REQUESTS.reset(token)
    assert calls==[0,4900,5000,5100]
    assert result.window_coverage=='PARTIAL' and not result.window_done
    assert result.acquisition_metadata['recovery_boundary']['start']==5100
    assert result.next_checkpoint['recovery_offset']==0
    assert result.next_checkpoint['head_keys']!=['old-anchor']
    assert result.acquisition_metadata['validated_request_ids']==['0','4900','5000']
    assert [r['physical_request_id']for r in events if r.get('list_validated')]==['0','4900','5000']
    calls.clear()
    again=await worker.poll(context.model_copy(update={'checkpoint':result.next_checkpoint}))
    assert calls==[0] and again.window_done and again.window_coverage=='COMPLETE'


async def test_sec_invalid_head_is_still_a_real_error():
    async def get(*a, **kw):return 200, {}, INVALID
    worker=LatestFilings(SimpleNamespace());worker._http=SimpleNamespace(get=get)
    with pytest.raises(ValueError,match='table_missing'):
        await worker.poll(ctx().model_copy(update={'acquisition_unit':'LATEST:html','bindings':[]}))
    assert not rejected_recovery_page('<title>Access Denied</title>Invalid parameter')
    assert not rejected_recovery_page(INVALID.decode()+'<table><tr><th>Accepted</th></tr></table>')


def test_ceg_patch_keeps_all_other_ir_settings(tmp_path):
    from scripts.ops.repair_ceg_transport_20261230 import apply
    from tests.fixtures.message_bus_v2 import _bus
    repo,bus=_bus(tmp_path/'bus.db')
    try:
        before=bus.require_source('corporate_ir_press_releases');r=apply(bus,before.version)
        after=bus.require_source(before.source_id)
        for a,b in zip(before.default_parameters['endpoints'],after.default_parameters['endpoints'],strict=True):
            if a['endpoint_id']=='ceg.press':
                assert b['parser_parameters']=={**a['parser_parameters'],'http_route':'direct'}
                assert b['target_interval_seconds']==a['target_interval_seconds']
            else:assert a==b
        assert r['changed'] and not apply(bus,after.version)['changed']
    finally:repo.close()


def test_ft_external_video_with_publisher_tracking_does_not_poison_text_feed():
    raw=read('ft.xml');video='<item><title>FT video</title><link>https://www.youtube.com/watch?v=FOub15jZg1g?syn-25a6b1a6=1</link></item>'
    raw=raw.replace('</channel>',video+'</channel>');d={}
    assert len(parse_feed('financial_times_massive',raw,NOW,diagnostics=d))==len(parse_feed('financial_times_massive',read('ft.xml'),NOW))
    assert d['non_article_entries'][0]['kind']=='external_video'
    assert d['non_article_entries'][0]['url'].startswith('https://www.youtube.com/')
    for url in ['https://other.test/watch?v=FOub15jZg1g','https://www.youtube.com/channel/abc','https://www.youtube.com/watch']:
        assert ft_non_article_kind(urlsplit(url))is None


async def test_google_three_fixed_lanes_never_retry_a_429(tmp_path):
    from tests.test_message_bus_v2_news_sources import _context
    context,repo=_context(tmp_path,'google_news_search_rss',{'search_terms':['Example']})
    calls=[];clients=[]
    for lane in range(3):
        def handler(request,lane=lane):calls.append(lane);return httpx.Response(429,headers={'Retry-After':'180'})
        clients.append(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    adapter=GoogleNewsSearchRssAdapter(DoxAgentSettings(_env_file=None),clients[0],direct_client=clients[1],third_client=clients[2])
    try:
        seen=set()
        for i in range(24):
            binding=context.binding.model_copy(update={'source_parameters':{'search_terms':['Company '+str(i)]}})
            c=context.model_copy(update={'binding':binding});before=len(calls)
            first=await adapter.poll(c);second=await adapter.poll(c)
            assert len(calls)==before+2 and calls[-1]==calls[-2]
            assert first.failures[0].error_code=='HTTP_RATE_LIMIT'
            assert first.acquisition_metadata['retry_after_seconds']==180
            assert first.acquisition_metadata['google_routing_lane']==second.acquisition_metadata['google_routing_lane']
            seen.add(calls[-1])
        assert seen=={0,1,2}
    finally:
        for client in clients:await client.aclose()
        repo.close()


@pytest.mark.asyncio
async def test_google_rss_tunnel_failure_changes_next_poll_only(tmp_path):
    from tests.test_message_bus_v2_news_sources import _context
    context, repo = _context(tmp_path, 'google_news_search_rss', {'search_terms':['Example']})
    calls = []
    clients = []
    for lane in range(3):
        def handler(request, lane=lane):
            calls.append(lane)
            if len(calls) == 1:
                raise httpx.ProxyError('tunnel unavailable')
            return httpx.Response(429, headers={'Retry-After':'180'})
        clients.append(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    adapter = GoogleNewsSearchRssAdapter(DoxAgentSettings(_env_file=None), clients[0],
                                        direct_client=clients[1], third_client=clients[2])
    try:
        with pytest.raises(httpx.ProxyError):
            await adapter.poll(context)
        assert len(calls) == 1
        limited = await adapter.poll(context)
        assert len(calls) == 2 and calls[0] != calls[1]
        assert limited.acquisition_metadata['retry_after_seconds'] == 180
        assert len(adapter._transport_down) == 1
    finally:
        for client in clients:
            await client.aclose()
        repo.close()
