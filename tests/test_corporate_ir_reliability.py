import copy
import json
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
        status,body,headers=next(self.responses)
        event=request_started('GET',spec.entry_url,admitted=True)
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
    key=(args[1][0].binding_id,args[2]);before=copy.deepcopy(store.states()[key]['state'])
    await worker.acquire(*args);await worker.acquire(*args)
    state=store.states()[key]['state']
    assert state['last_error_code']=='IR_HTTP_403'
    assert state['ir_http_status']==403 and state['ir_consecutive_failures']==2
    assert state['checkpoint']==before['checkpoint']
    assert state['last_success_at']==before['last_success_at']
    with store.connect() as db:
        endpoint=json.loads(db.execute('select head_json from units where binding_id=? and unit=?',key).fetchone()[0])['ir_endpoint']
    assert endpoint['status']=='failed' and endpoint['http_status']==403
    assert endpoint['consecutive_failures']==2 and 'IR_HTTP_403' in endpoint['last_error_message']
    await worker.acquire(*args)
    state=store.states()[key]['state']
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
    state=store.states()[(args[1][0].binding_id,args[2])]['state']
    assert state['status']=='succeeded' and state['checkpoint']['ir_state']['checkpoint']['listing_url']==new
    await worker.acquire(*args)
    assert len(http.calls)==4 and http.calls[-1][0].entry_url==new
    assert http.calls[-1][1]['headers']=={'If-None-Match':'new'}


async def test_bad_snow_model_cools_without_advancing_cursor_or_hiding_404(tmp_path):
    http=Http([(404,'missing',{}),(200,'{}',{})])
    worker,store,args=await plane(tmp_path,'SNOW',http)
    await worker.acquire(*args)
    state=store.states()[(args[1][0].binding_id,args[2])]['state']
    assert state['last_error_code']=='IR_HTTP_404' and state['ir_http_status']==404
    assert 'listing discovery' in state['last_error_message']
    assert state.get('checkpoint',{})=={}
    assert state['retry_not_before']>utc_now().isoformat()
