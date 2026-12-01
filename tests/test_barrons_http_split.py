import json
from contextlib import asynccontextmanager
from datetime import UTC,datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs,urlsplit

from doxagent.message_bus_v2.industry_sources import IndustryListingAdapter
from doxagent.message_bus_v2.barrons_sources import render_news_feeds
from doxagent.message_bus_v2.poll_trace import REQUESTS,request_started
from doxagent.message_bus_v2.manifests import initial_sources
from doxagent.message_bus_v2.schema import PollContext,TickerSourceBinding


@asynccontextmanager
async def permit():yield


async def test_http_successful_channels_survive_one_failed_browser_fallback():
    calls=[];captured=[];events=[]
    class Session:
        async def request(self,method,url,**kwargs):
            channel=parse_qs(urlsplit(url).query)['channel'][0];calls.append(('http',channel,kwargs['proxy']))
            status=403 if channel=='Barrons' else 200
            payload=(Path(__file__).parent/'fixtures/barrons-press-releases.json').read_text(encoding='utf-8-sig') if channel=='BarronsPressReleases' else json.dumps({'blocks':[{'$type':'News.MoreHeadlinesCard','contentSource':'ChartingSymbol','contentFeed':channel,'count':0}]})
            e=request_started(method,url,admitted=True)
            return SimpleNamespace(status_code=status,text=payload,bus_request_event=e)
        async def close(self):pass
    async def browser(url,**kw):
        calls.append(('browser',kw['recipe_parameters']['channel']))
        raise RuntimeError('real access refusal')
    async def capture(messages,checkpoint,**kw):captured.append((messages,checkpoint,kw))
    source=next(s for s in initial_sources() if s.source_id=='barrons_ticker_news')
    binding=TickerSourceBinding(ticker='ALM',source_id=source.source_id,binding_id='ALM:'+source.source_id)
    adapter=IndustryListingAdapter(SimpleNamespace(get=browser),'barrons');adapter._public_session=Session()
    token=REQUESTS.set(events)
    try:
        result=await adapter.poll(PollContext(ticker='ALM',source=source,binding=binding,requested_at=datetime(2026,12,1,tzinfo=UTC),request_permit=permit,on_page=capture,query_plan={'barrons_route':'sg-standard-1'}))
        assert len([x for x in calls if x[0]=='http'])==3
        assert [x for x in calls if x[0]=='browser']==[('browser','Barrons')]
        assert result.messages and result.failures and not result.window_done
        assert set(result.next_checkpoint['channels'])=={'BarronsDowJonesNetwork','BarronsPressReleases'}
        assert result.acquisition_metadata['barrons_observation']['http_completed']==2
        assert all(x.raw_payload['section']=='press_releases' for x in result.messages)
        assert len(result.acquisition_metadata['validated_request_ids'])==2
        assert captured
    finally:REQUESTS.reset(token);await adapter.close()
