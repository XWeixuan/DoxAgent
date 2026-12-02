"""Bounded read-only W4 rollout proof; never output environment dictionaries."""
import json,subprocess,sys,hashlib,datetime
from pathlib import Path
commit=sys.argv[1];root=Path('/var/lib/doxagent/releases');directory=root/('dynamic-ownership-'+commit[:12])
m=json.loads((directory/'manifest.private.json').read_text());state=json.loads((root/'state.json').read_text())
out=dict(commit=commit,checked_at=datetime.datetime.now(datetime.timezone.utc).isoformat(),roles={},rollback={})
for role,candidate in m['components'].items():
 i=json.loads(subprocess.check_output(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
 e=dict(v.split('=',1) for v in i['Config']['Env']);current=state['components'][role]
 out['roles'][role]=dict(image=i['Image'],running=i['State']['Running'],health=i['State'].get('Health',{}).get('Status'),restart_count=i['RestartCount'],started_at=i['State']['StartedAt'],matches_candidate=i['Image']==candidate['image'],previous=current.get('previous',{}).get('image'),observed_commit=current.get('current',{}).get('commit'))
 expected=m['hashes'][role]
 check="import hashlib,json; expected="+repr(expected)+";print(json.dumps([p for p,h in expected.items() if hashlib.sha256(open('/app/'+p,'rb').read()).hexdigest()!=h]))"
 out['roles'][role]['hash_mismatches']=json.loads(subprocess.check_output(['docker','exec',i['Id'],'python','-c',check]))
 if role=='v2-scheduler':
  out['scheduler_config']={k:e.get(k) for k in ['DOXAGENT_PERSISTENT_RUNTIME_V2_W4_ENABLED','DOXAGENT_PERSISTENT_RUNTIME_V2_W4_REASONING_EFFORT','DOXAGENT_PERSISTENT_RUNTIME_V2_LIGHTWEIGHT_W3_SOL','DOXAGENT_W3_FAST_SOURCE_IDS','DOXAGENT_PERSISTENT_RUNTIME_V2_API_PROFILE','DOXAGENT_CODEX_WORKER_W3_SERVICE_TIER']}
  started=i['State']['StartedAt']
 if role=='codex-worker':out['worker_global_tier']=e.get('DOXAGENT_CODEX_WORKER_W3_SERVICE_TIER')
for name in ['state.json.before.private','compose.current.json.before.private']:
 p=directory/name;out['rollback'][name]=dict(exists=p.exists(),mode=oct(p.stat().st_mode&0o777) if p.exists() else None)
inner=r"""
import sqlite3,json
from doxagent.v2_read.native_content import NativeContent
from doxagent.persistent_runtime_v2.schema import RuntimeCase
path='/data/runtime/runtime.sqlite3';d=sqlite3.connect('file:'+path+'?mode=ro',uri=True);d.execute('pragma query_only=ON')
start=__START__
rows=d.execute('select case_id,payload_json from runtime_v2_cases where rowid>(select coalesce(max(rowid),0)-100 from runtime_v2_cases) and created_at>=? order by rowid desc limit 40',(start,)).fetchall()
ticker_by_id=dict(d.execute('select case_id,ticker from runtime_v2_cases where rowid>(select coalesce(max(rowid),0)-100 from runtime_v2_cases)'))
headers=[dict(case_id=cid,ticker=ticker_by_id.get(cid),running_mode=json.loads(raw).get('version_pin',{}).get('running_mode','FULL'),w4_status=json.loads(raw).get('w4_status')) for cid,raw in rows]
selected=[];seen=set();codec=NativeContent(path)
for cid,raw in rows:
 header=json.loads(raw);status=header.get('w4_status')
 if status is None and (header.get('route') or {}).get('primary_route')=='W3':status='FULL_W3_SAMPLE'
 if status not in ('OK','FAILED','SKIPPED_SOURCE','FULL_W3_SAMPLE') or status in seen:continue
 seen.add(status);case=RuntimeCase.model_validate(codec.decode(header))
 turns=d.execute('select payload_json from runtime_v2_turns where case_id=?',(cid,)).fetchall()
 clean=[]
 for (raw_,) in turns:
  t=json.loads(raw_);clean.append(dict(lane=t.get('lane'),round=t.get('round_name'),status=t.get('status'),model=t.get('model'),effort=t.get('reasoning_effort'),input_tokens=t.get('input_tokens'),output_tokens=t.get('output_tokens')))
 effects=d.execute('select effect_type,status from runtime_v2_effects where case_id=?',(cid,)).fetchall()
 selected.append(dict(case_id=cid,ticker=case.ticker,mode=case.runtime_mode,source_id=case.source.source_id,w4_status=case.w4_status,w4_decision=case.w4_result.decision if case.w4_result else None,exemption=case.w4_exemption,w1=case.w1_final.result if case.w1_final else None,route=case.route.primary_route if case.route else None,w4_settings=case.frozen_inputs.get('models',{}).get('rounds',{}).get('W4:R1'),w3_profile=case.frozen_inputs.get('w3_execution_profile'),turns=clean,effects=effects))
from doxagent.settings import DoxAgentSettings
c=sqlite3.connect('file:'+DoxAgentSettings().ticker_initialization_control_path+'?mode=ro',uri=True);c.execute('pragma query_only=ON')
active=c.execute("select r.ticker,coalesce(json_extract(r.payload,'$.running_mode'),'FULL') from activation_revisions r join ticker_active_revision a on a.revision_id=r.revision_id").fetchall()
print(json.dumps(dict(since=start,observed_new_case_count=len(rows),headers=headers,samples=selected,active_modes=active)))
""".replace('__START__',repr(datetime.datetime.fromisoformat(started).isoformat()))
r=subprocess.run(['docker','exec','-i','doxagent-v2-v2-scheduler-1','python','-'],input=inner.encode(),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
out['case_probe']=json.loads(r.stdout) if r.returncode==0 else dict(error=r.stderr.decode()[-1200:])
print(json.dumps(out,indent=2))
