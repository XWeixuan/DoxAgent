from types import SimpleNamespace
import pytest,httpx
from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.polling_cadence import unit_interval

def test_ir_override_and_original_floor():
 s=SimpleNamespace(source_id='corporate_ir_press_releases',default_parameters={})
 assert unit_interval(s,'IR:mu.ir',2)==30
 s.default_parameters={'endpoint_intervals':{'mu.ir':5,'intc.press':2}}
 assert unit_interval(s,'IR:mu.ir',20)==5
 assert unit_interval(s,'IR:intc.press',20)==2
 assert unit_interval(s,'TAIL:IR:mu.ir',20)==30

async def test_micron_freshness_uses_collector_budget_and_preserves_body_url():
 urls=[]
 def send(request):
  urls.append(str(request.url));return httpx.Response(200,text='ok')
 spec=next(s for s in initial_endpoints() if s.endpoint_id=='mu.newsroom')
 spec=spec.model_copy(update={'parser_parameters':{'fresh_poll_seconds':2}})
 async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as c:
  h=PublicHttp(c);await h.fetch(spec);await h.fetch(spec,url='https://www.micron.com/article')
 assert '_ir_poll=' in urls[0] and urls[1]=='https://www.micron.com/article'

@pytest.mark.parametrize('endpoint', ['mu.ir','be.press','intc.press'])
async def test_q4_fast_tick_does_not_repeat_slow_rss(monkeypatch, endpoint):
 from datetime import timedelta
 from doxagent.message_bus_v2 import rss_http_race as race
 from doxagent.message_bus_v2.schema import PollResult,utc_now
 spec=next(s for s in initial_endpoints() if s.endpoint_id==endpoint)
 context=SimpleNamespace(checkpoint={'race_lanes':{'rss':{'_rss_next_due':(utc_now()+timedelta(seconds=30)).isoformat()}}},binding=SimpleNamespace(binding_id=spec.owner_ticker+':corporate_ir_press_releases'),source=SimpleNamespace(default_parameters={'endpoint_intervals':{'mu.ir':5}}))
 async def execute(c,runners):
  assert set(runners)=={'http'}
  return PollResult(next_checkpoint=c.checkpoint)
 monkeypatch.setattr(race,'execute',execute)
 result=await race.poll_ir(None,SimpleNamespace(listing_http=None),spec,context)
 assert result.next_checkpoint['race_lanes']['rss']['_rss_next_due']
