import copy
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.collection_plane.config import Configuration
from doxagent.message_bus_v2.collection_plane.observability import states_from_heads
from doxagent.message_bus_v2.collection_plane.store import AcquisitionStore
from doxagent.message_bus_v2.collection_plane.worker import Collector
from doxagent.message_bus_v2.corporate_ir.http import Capture
from doxagent.message_bus_v2.corporate_ir.snowflake import (
    LISTING_MODEL_URL, LISTING_URL, listing_url_from_model,
)
from doxagent.message_bus_v2.poll_trace import request_started
from doxagent.message_bus_v2.schema import utc_now
from tests.test_corporate_ir import configured


def head(binding, endpoint, status, *, required=1):
    return {'binding_id': binding, 'unit': 'IR:'+endpoint, 'required': required,
            'head_json': json.dumps({'status':status, 'last_capture_at':'2026-12-01T00:00:00Z',
                'last_error_code':'IR_HTTP_403' if status=='failed' else None,
                'last_error_message':'IR_HTTP_403: Access Denied' if status=='failed' else None,
                'ir_endpoint':{'endpoint_id':endpoint,'status':status}})}


def test_ir_failures_are_current_and_ticker_local_despite_old_captures():
    rows=[head('COHR:ir','corporate','failed'),head('COHR:ir','financial','failed'),
          head('RKLB:ir','ir','failed'),head('RKLB:ir','updates','succeeded'),
          head('IONQ:ir','press','succeeded'),head('SMMT:ir','press','failed',required=-1)]
    states=states_from_heads(rows,None)
    assert states['COHR:ir']['status']==states['RKLB:ir']['status']=='failed'
    assert states['COHR:ir']['last_error_message']=='IR_HTTP_403: Access Denied'
    assert states['IONQ:ir']['status']=='succeeded'
    assert states['SMMT:ir']['status']=='disabled'
    rows[0]=head('COHR:ir','corporate','succeeded');rows[1]=head('COHR:ir','financial','succeeded')
    assert states_from_heads(rows,None)['COHR:ir']['last_error_code'] is None


def test_config_patch_preserves_intervals_body_recipe_and_other_endpoints(tmp_path):
    from scripts.ops.ir_reliability_config_20261206 import parameters
    _,_,source,_,_,_=configured(tmp_path,'COHR')
    params=copy.deepcopy(source.default_parameters)
    params['endpoint_intervals']={'cohr.corporate':1,'cohr.financial':1,'snow.press':2}
    params['endpoints'][0]['parser_parameters']['body_http_route']='us-standard-5'
    source=source.model_copy(update={'default_parameters':params})
    result,changes=parameters(source,'cohr-rklb')
    assert result['endpoint_intervals']==params['endpoint_intervals']
    changed={x['endpoint_id'] for x in changes}
    assert changed=={'cohr.corporate','cohr.financial','rklb.ir'}
    for before,after in zip(params['endpoints'],result['endpoints']):
        if before['endpoint_id'] not in changed:assert before==after
        if 'body_http_route' in before['parser_parameters']:
            assert after['parser_parameters']['body_http_route']==before['parser_parameters']['body_http_route']
    assert parameters(source.model_copy(update={'default_parameters':result}),'cohr-rklb')[1]==[]


class Http:
    def __init__(self, responses):
        self.responses=iter(responses);self.calls=[]

    async def fetch(self,spec,**kwargs):
        self.calls.append((spec,kwargs))
        value=next(self.responses)
        event=request_started('GET',spec.entry_url,admitted=True)
        if isinstance(value,Exception):
            raise value
        status,body,headers=value
        event.update(status_code=status,response_received_at=utc_now().isoformat())
        return Capture(status,spec.entry_url,body,headers,len(body.encode()))


async def plane(tmp_path,ticker,http):
    repo,_,source,binding,adapter,_=configured(tmp_path,ticker)
    cfg=Configuration(sources={source.source_id:source},bindings={binding.binding_id:binding},seeds={},realtime=True)
    adapter.http=http
    store=AcquisitionStore(tmp_path/'acquisition.sqlite3',initialize=True)
    worker=Collector(SimpleNamespace(message_bus_v2_sqlite_path=str(repo.path)),
        SimpleNamespace(resolve=lambda *a,**k:adapter),store=store,config_loader=lambda *a,**k:cfg)
    await worker.refresh(seeds=True)
    args=next(a for a in worker.desired.values() if a[2].startswith('IR:'))
    return worker,store,args


async def test_current_ir_http_error_and_recovery_preserve_business_checkpoint(tmp_path):
    raw=(Path(__file__).parent/'fixtures/corporate_ir/cohr.corporate.txt').read_text(encoding='utf-8')
    http=Http([(200,raw,{'etag':'baseline'}),(403,'Access Denied',{}),(403,'Access Denied',{}),(304,'',{})])
    worker,store,args=await plane(tmp_path,'COHR',http)
    await worker.acquire(*args)
    key=(args[1][0].binding_id,args[2]);before=copy.deepcopy(observed_states(store)[key]['state'])
    await worker.acquire(*args);await worker.acquire(*args)
    state=observed_states(store)[key]['state']
    assert state['last_error_code']=='IR_HTTP_403'
    assert state['ir_http_status']==403 and state['ir_consecutive_failures']==2
    assert state['checkpoint']==before['checkpoint']
    assert state['last_success_at']==before['last_success_at']
    endpoint=next(json.loads(r['head_json'])['ir_endpoint'] for r in store.head_rows()
                  if (r['binding_id'],r['unit'])==key)
    assert endpoint['status']=='failed' and endpoint['http_status']==403
    assert endpoint['consecutive_failures']==2 and 'IR_HTTP_403' in endpoint['last_error_message']
    # An explicitly invoked waiting cycle makes no network request or new failure.
    await worker.acquire(*args)
    assert len(http.calls)==3 and observed_states(store)[key]['state']['ir_consecutive_failures']==2
    worker.states[key]['state']['retry_not_before']=(utc_now()-timedelta(seconds=1)).isoformat()
    await worker.acquire(*args)
    state=observed_states(store)[key]['state']
    assert state['status']=='succeeded' and state['last_error_code'] is None
    assert state['last_error_message'] is None and state['ir_consecutive_failures']==0


def advertised_model(url):
    return {':items':{'root':{':items':{'filterable_resources':{'searchConfig':{
        'searchApiPath':url,'searchFeaturedApiPath':url.replace('.filter.json','.featured-filter.json')}}}}}}


def test_snow_discovery_uses_advertised_api_and_original_query_only():
    new=LISTING_URL.split('?')[0].replace('container_copy_30927','container_copy_new')
    assert listing_url_from_model(advertised_model(new),LISTING_URL)==new+'?'+LISTING_URL.split('?')[1]
    with pytest.raises(ValueError):
        listing_url_from_model(advertised_model('https://other.example/filterable_resources.filter.json'),LISTING_URL)
    with pytest.raises(ValueError):
        listing_url_from_model({},LISTING_URL)


async def test_snow_404_relearns_once_then_uses_validated_listing_without_model_poll(tmp_path):
    new=LISTING_URL.replace('container_copy_30927','container_copy_current')
    raw=(Path(__file__).parent/'fixtures/corporate_ir/snow.model.txt').read_text(encoding='utf-8')
    http=Http([(404,'missing',{}),(200,json.dumps(advertised_model(new.split('?')[0])),{}),
               (200,raw,{'etag':'new'}),(304,'',{})])
    worker,store,args=await plane(tmp_path,'SNOW',http)
    await worker.acquire(*args)
    assert [s.entry_url for s,_ in http.calls]==[LISTING_URL,LISTING_MODEL_URL,new]
    assert http.calls[-1][1]=={}
    state=observed_states(store)[(args[1][0].binding_id,args[2])]['state']
    assert state['status']=='succeeded' and state['checkpoint']['ir_state']['checkpoint']['listing_url']==new
    await worker.acquire(*args)
    assert len(http.calls)==4 and http.calls[-1][0].entry_url==new
    assert http.calls[-1][1]['headers']=={'If-None-Match':'new'}


async def test_bad_snow_model_cools_without_advancing_cursor_or_hiding_404(tmp_path):
    http=Http([(404,'missing',{}),(200,'{}',{})])
    worker,store,args=await plane(tmp_path,'SNOW',http)
    await worker.acquire(*args)
    state=observed_states(store)[(args[1][0].binding_id,args[2])]['state']
    assert state['last_error_code']=='IR_HTTP_404' and state['ir_http_status']==404
    assert 'listing discovery' in state['last_error_message']
    assert state.get('checkpoint',{})=={}
    assert state['retry_not_before']>utc_now().isoformat()


async def test_ir_429_honors_retry_after_with_no_requests_during_wait(tmp_path):
    http=Http([(429,'limited',{'retry-after':'120'})])
    worker,store,args=await plane(tmp_path,'COHR',http)
    await worker.acquire(*args)
    key=(args[1][0].binding_id,args[2]);state=observed_states(store)[key]['state']
    assert state['last_error_code']=='IR_HTTP_429' and state['ir_http_status']==429
    assert state['retry_not_before']>(utc_now()+timedelta(seconds=115)).isoformat()
    await worker.acquire(*args)
    assert len(http.calls)==1 and observed_states(store)[key]['state']['ir_consecutive_failures']==1


async def test_explicit_403_retry_after_survives_configured_route_change(tmp_path):
    http=Http([(403,'limited',{'retry-after':'120'})])
    worker,store,args=await plane(tmp_path,'COHR',http)
    await worker.acquire(*args)
    key=(args[1][0].binding_id,args[2]);options=dict(args[3]);spec=options['ir_spec']
    options['ir_spec']=spec.model_copy(update={'parser_parameters':{**spec.parser_parameters,'http_route':'sg-standard-1'}})
    await worker.acquire(*args[:3],options)
    assert len(http.calls)==1
    assert observed_states(store)[key]['state']['retry_not_before']>(utc_now()+timedelta(seconds=115)).isoformat()


async def test_route_change_releases_only_old_403_cooldown(tmp_path):
    raw=(Path(__file__).parent/'fixtures/corporate_ir/cohr.corporate.txt').read_text(encoding='utf-8')
    http=Http([(403,'denied',{}),(403,'denied',{}),(200,raw,{})])
    worker,store,args=await plane(tmp_path,'COHR',http)
    await worker.acquire(*args);await worker.acquire(*args)
    key=(args[1][0].binding_id,args[2]);options=dict(args[3]);spec=options['ir_spec']
    options['ir_spec']=spec.model_copy(update={'parser_parameters':{**spec.parser_parameters,'http_route':'sg-standard-1'}})
    await worker.acquire(*args[:3],options)
    assert len(http.calls)==3 and observed_states(store)[key]['state']['status']=='succeeded'


async def test_no_http_response_does_not_reuse_previous_attempts_status_code(tmp_path):
    http=Http([(403,'denied',{}),TimeoutError('read timed out')])
    worker,store,args=await plane(tmp_path,'COHR',http)
    await worker.acquire(*args);await worker.acquire(*args)
    state=observed_states(store)[(args[1][0].binding_id,args[2])]['state']
    assert state['last_error_code']=='TimeoutError' and state['ir_http_status'] is None


async def test_body_route_precedence_does_not_change_listing_route():
    from unittest.mock import AsyncMock
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
    from doxagent.message_bus_v2.technology_sources import Capture as RoutedCapture
    spec=next(x for x in initial_endpoints() if x.endpoint_id=='cohr.corporate')
    spec=spec.model_copy(update={'parser_parameters':{'http_route':'sg-standard-1','body_http_route':'us-standard-5'}})
    fetch=AsyncMock(return_value=RoutedCapture(200,spec.entry_url,'ok',{}))
    http=PublicHttp();http.routed_http=SimpleNamespace(fetch=fetch,close=AsyncMock())
    try:
        await http.fetch(spec)
        assert fetch.call_args.args[1].route=='sg-standard-1'
        await http.fetch(spec,url='https://ir.coherent.com/news-events/press-release/example')
        assert fetch.call_args.args[1].route=='us-standard-5'
    finally:await http.close()


async def test_ir_race_keeps_lane_retry_after_without_slowing_healthy_lane():
    from tests.test_rss_http_race import context,response
    from doxagent.message_bus_v2.rss_http_race import execute
    from doxagent.message_bus_v2.schema import PollResult
    from unittest.mock import AsyncMock
    ctx=context();ctx.source=ctx.source.model_copy(update={'source_id':'corporate_ir_press_releases'})
    retry=utc_now()+timedelta(seconds=120)
    http=AsyncMock(return_value=PollResult(site_access_deferred=True,
        site_access_deferred_reason='IR_HTTP_429',site_access_retry_not_before=retry))
    async def rss(cp):return response('rss')
    first=await execute(ctx,{'http':http,'rss':rss})
    assert not first.failures and first.site_access_retry_not_before is None
    assert first.next_checkpoint['race_lanes']['http']['retry_at']==retry.isoformat()
    ctx.checkpoint=first.next_checkpoint
    second=await execute(ctx,{'http':http,'rss':rss})
    assert not second.failures and http.await_count==1
    # Both lanes blocked must retain the publisher's explicit wait in scheduler state.
    ctx.checkpoint={}
    blocked=await execute(ctx,{'http':http,'rss':http})
    assert blocked.failures and blocked.site_access_retry_not_before==retry


def observed_states(store):
    # Lean schema buffers volatile health; flush before asserting persisted receipts.
    store.flush()
    return store.states()
