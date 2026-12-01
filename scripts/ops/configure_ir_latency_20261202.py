"""Approved IR-only cadence/capacity update, preserving bindings and receipts."""
import argparse,json,os
from pathlib import Path
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor
p=argparse.ArgumentParser();p.add_argument('--interval',type=int,choices=[1,2,5],required=True);p.add_argument('--receipt',type=Path,required=True);a=p.parse_args()
r=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False);old=r.get_source('corporate_ir_press_releases');params=dict(old.default_parameters)
params['endpoint_intervals']={e['endpoint_id']:(5 if e['endpoint_id'] in {'be.press','mu.ir','uamy.press','nbis.press','onds.press'} else (1 if a.interval==1 and e['endpoint_id'] in {'ceg.press','cohr.corporate','cohr.financial','intc.press','coin.ir','alm.press'} else 2 if a.interval==1 else a.interval)) for e in params['endpoints']}
# Intel returned WAF 202 at 1s; retain its original cadence until natural recovery.
params['endpoint_intervals']['intc.press']=20
params['endpoints']=[{**e,'parser_parameters':{**e['parser_parameters'],'fresh_poll_seconds':max(2,a.interval)}} if e['endpoint_id']=='mu.newsroom' else e for e in params['endpoints']]
params['endpoints']=[{**e,'parser_parameters':{**e['parser_parameters'],'http_route':'us-standard-5'}} if e['endpoint_id'] in {'intc.press','mu.ir','be.press','onds.press'} else e for e in params['endpoints']]
schema={**old.parameter_schema,'properties':{**old.parameter_schema.get('properties',{}),'endpoint_intervals':{'type':'object','additionalProperties':{'type':'integer','minimum':1}}}}
patch=dict(default_parameters=params,parameter_schema=schema,scheduler_constraints={**old.scheduler_constraints.model_dump(mode='json'),'capacity_mode':'fixed','max_concurrency':16 if a.interval!=1 else 32})
os.umask(0o077);a.receipt.parent.mkdir(exist_ok=True,parents=True)
with a.receipt.open('x') as f:json.dump(old.model_dump(mode='json'),f)
x=MessageBusV2Service(r).update_source(old.source_id,patch,actor=UpdateActor.AGENT,reason='Approved IR highest-priority latency optimization; endpoint cadence and bounded capacity')
print(json.dumps({'version':x.version,'interval':a.interval,'capacity':x.scheduler_constraints.max_concurrency,'endpoint_intervals':params['endpoint_intervals']}))
