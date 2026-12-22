"""Run in a candidate with the production data volume mounted read-only, network disabled."""
import json
import statistics
import time
from pathlib import Path

from jsonschema import Draft7Validator
from doxagent.api_v2.nwd_view import NwdView
from doxagent.nwd.repository import NwdRepository
from doxagent.persistent_runtime_v2.journal import RuntimeJournal

j=RuntimeJournal('/data/runtime/runtime.sqlite3',initialize=False)
view=NwdView(j)
old=NwdRepository(j)
out={}
for name,call in [('old_status',lambda:dict(config=old.config().model_dump(),effective=j.get('nwd_control','applied'),cases=old.list_cases(50))),('new_status',lambda:view.status(50))]:
    sample=[]
    for _ in range(3):
        start=time.perf_counter();value=call();sample.append(round((time.perf_counter()-start)*1000,3))
    out[name]={'milliseconds':sample,'json_bytes':len(json.dumps(value).encode()),'listed':len(value['cases'])}
schema=json.loads(Path('/probe/wire-schema.json').read_text())
meta=dict(contract_version='2.0.0-draft.2',workflow_generation='V2',request_id='probe',view_id=None,
    scope_key='strategy:NWD',as_of='2026-12-23T00:00:00Z',representation_revision='probe',freshness='FRESH',refresh_error=None)
value=view.status(50)
out['metrics']=value['metrics']
out['schema_status_ok']=True
Draft7Validator({**schema,'$ref':'#/definitions/WireNwdStatus'}).validate(dict(data=dict(strategy_id='NWD',mode='INTENTS_ONLY',installed=True,**value),meta=meta))
if value['cases']:
    identity=value['cases'][0]['case_id']
    start=time.perf_counter();detail=view.case(identity)
    out['detail_ms']=round((time.perf_counter()-start)*1000,3)
    Draft7Validator({**schema,'$ref':'#/definitions/WireNwdCase'}).validate(dict(data=detail,meta=meta))
    out['schema_detail_ok']=True
out['mode']='production volume read-only, no network, no Worker/model requests'
print(json.dumps(out,indent=2))
