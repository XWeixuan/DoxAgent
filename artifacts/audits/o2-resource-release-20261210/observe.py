"""Bounded, read-only post-release snapshot; never creates jobs or models."""
import contextlib,json,subprocess,sqlite3,time
from pathlib import Path

def call(args,**kw):return subprocess.check_output(args,text=True,timeout=30,**kw)
def connect(path):return contextlib.closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2))

ids=call(['docker','ps','-aq']).split()
containers=json.loads(call(['docker','inspect',*ids]))
out={'at':time.time(),'containers':{c['Name']:dict(id=c['Id'],image=c['Image'],
    status=c['State']['Status'],restart=c['RestartCount'],oom=c['State']['OOMKilled'],
    health=c['State'].get('Health',{}).get('Status'),started=c['State']['StartedAt'],
    memory=c['HostConfig']['Memory'],swap=c['HostConfig']['MemorySwap']) for c in containers}}
worker=next(c for c in containers if c['Name']=='/doxagent-v2-codex-worker-1')
data=Path(next(m['Source'] for m in worker['Mounts'] if m['Destination']=='/data'))
with connect(data/'workspaces/worker-jobs.sqlite3') as db:
    out['active_jobs']=[dict(id=r[0],status=r[1]) for r in db.execute("SELECT id,status FROM jobs WHERE status IN ('queued','running') LIMIT 60")]
    recent=[json.loads(r[0]) for r in db.execute('SELECT payload FROM jobs ORDER BY rowid DESC LIMIT 80')]
    keys=['job_id','run_id','status','error_code','created_at','started_at','finished_at','execution_phase']
    out['recent_jobs']=[{**{k:j.get(k) for k in keys},'release':{k:v for k,v in j.get('resource_receipt',{}).items() if k.startswith(('release','physical_exit','idle_handoff'))}} for j in recent]
with connect(data/'runtime/runtime.sqlite3') as db:
    out['active_runtime']=[dict(zip(['id','ticker','kind','status'],r)) for r in db.execute("SELECT id,ticker,kind,status FROM runtime_tasks WHERE status IN ('PENDING','RUNNING') LIMIT 100")]
with connect(data/'read/v2.sqlite3') as db:
    out['recent_cases']=[dict(id=r[0],ticker=r[1],sort_key=r[2],non_model=json.loads(r[3]).get('non_model_seconds')) for r in db.execute("SELECT id,ticker,sort_key,payload FROM object_current WHERE kind='case' ORDER BY rowid DESC LIMIT 80")]
code='''import json,urllib.request
from doxagent.settings import DoxAgentSettings
s=DoxAgentSettings();out={}
for name in ('resources','w3/readiness'):
 r=urllib.request.Request(s.codex_worker_base_url.rstrip('/')+'/v1/'+name,headers={'Authorization':'Bearer '+s.codex_worker_bearer_token})
 with urllib.request.urlopen(r,timeout=12) as f:out[name]=json.load(f)
print(json.dumps(out))
'''
try:out['worker_api']=json.loads(call(['docker','exec','-i','doxagent-v2-v2-scheduler-1','python','-'],input=code))
except Exception as exc:out['worker_api_error']=type(exc).__name__
generation=out.get('worker_api',{}).get('resources',{}).get('generation')
if generation:
    with connect(data/'workspaces/worker-jobs.sqlite3') as db:
        out['current_ready']=[dict(scope=r[0],count=r[1]) for r in db.execute("SELECT scope,count(*) FROM w3_ready_slots WHERE generation=? AND state='READY' GROUP BY scope",(generation,))]
out['memory']={line.split(':')[0]:line.split(':')[1].strip() for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemAvailable:','AnonPages:','SwapFree:','Dirty:','Writeback:'))}
out['psi']={name:Path('/proc/pressure',name).read_text() for name in ('cpu','memory','io')}
aggregate=Path('/sys/fs/cgroup/doxagent.slice/doxagent-app.slice')
out['aggregate']={n:(aggregate/n).read_text().strip() for n in ('memory.high','memory.max','memory.swap.max','memory.current','memory.events','memory.pressure') if (aggregate/n).exists()}
out['vmstat']=call(['vmstat','1','3'])
print(json.dumps(out))
