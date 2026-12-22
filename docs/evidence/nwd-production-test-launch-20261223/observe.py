"""Bounded read-only launch acceptance. No article bodies, secrets or model requests."""
import datetime as dt
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

base = Path('/var/lib/docker/volumes/doxagent-v2_v2-data/_data')
now = dt.datetime.fromisoformat(sys.argv[2]) if len(sys.argv)>2 else dt.datetime.now(dt.timezone.utc)
since = sys.argv[1] if len(sys.argv)>1 else (now-dt.timedelta(minutes=20)).isoformat()
out = {'at':now.isoformat(), 'since':since}

def connect(path):
    d = sqlite3.connect(f'file:{base/path}?mode=ro',uri=True,timeout=1)
    d.row_factory = sqlite3.Row
    deadline = time.monotonic()+10
    d.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
    d.execute('pragma query_only=ON')
    return d

def percentile(values):
    v=sorted(x for x in values if x is not None and x>=0)
    return {'n':len(v),'p50':v[len(v)//2] if v else None,
            'p95':v[min(len(v)-1,int(len(v)*.95))] if v else None,'max':max(v) if v else None}

def seconds(a,b):
    try:return (dt.datetime.fromisoformat(a.replace('Z','+00:00'))-dt.datetime.fromisoformat(b.replace('Z','+00:00'))).total_seconds()
    except (ValueError,TypeError,AttributeError):return None

d=connect('bus/bus.sqlite3')
rows=[dict(r) for r in d.execute('select source_id,ticker,state,created_at,initial_decision_at,consumable_at,'
    'processing_started_at,first_discovered_at from live_deliveries where julianday(created_at)>=julianday(?) and julianday(created_at)<julianday(?) order by created_at desc limit 10001',(since,now.isoformat()))]
assert len(rows)<10001
out['deliveries']={}
for kind, subset in [('ordinary',[r for r in rows if r['ticker']!='NWD']),('nwd',[r for r in rows if r['ticker']=='NWD'])]:
    out['deliveries'][kind]={'n':len(subset),'decision_s':percentile([seconds(r['initial_decision_at'],r['created_at']) for r in subset]),
        'processing_to_decision_s':percentile([seconds(r['initial_decision_at'],r['processing_started_at']) for r in subset]),
        'discovery_to_consumable_s':percentile([seconds(r['consumable_at'],r['first_discovered_at']) for r in subset])}
out['bus_hot_states']=[dict(r) for r in d.execute("select ticker='NWD' as nwd,state,count(*) as n,min(created_at) as oldest from live_deliveries group by 1,2")]
out['bindings']=[dict(r) for r in d.execute("select ticker,source_id,enabled from ticker_source_bindings where ticker='NWD'")]
out['articles']=[dict(r) for r in d.execute('select source_id,count(*) as n,sum(fetch_total) as fetches,sum(full_total) as full from live_articles where first_seen_at>=? and julianday(first_seen_at)>=julianday(?) and julianday(first_seen_at)<julianday(?) group by source_id',(since,since,now.isoformat()))]
d.close()
d=connect('bus/acquisition.sqlite3')
out['inbox']=dict(d.execute('select count(*) as n,min(observed_at) as oldest from capture_inbox').fetchone())
out['physical_work']=[dict(r) for r in d.execute('select source_id,count(*) as n from collector_work group by source_id')]
d.close()
d=connect('runtime/runtime.sqlite3')
out['nwd_config']=[dict(r) for r in d.execute("select key,payload from runtime_values where namespace='nwd_control'")]
out['nwd_cases']=[dict(r) for r in d.execute("select key,json_extract(payload,'$.status') as status,json_extract(payload,'$.created_at') as created_at,json_extract(payload,'$.updated_at') as updated_at,json_extract(payload,'$.target_ticker') as target,json_extract(payload,'$.freshness_seconds') as freshness_seconds,json_extract(payload,'$.error') as error,json_extract(payload,'$.worker_job_id') as worker_job_id,json_extract(payload,'$.attempts') as attempts from runtime_values where namespace='nwd_cases' order by key limit 2000")]
out['nwd_intents']=d.execute("select count(*) from runtime_values where namespace='nwd_intents'").fetchone()[0]
out['nwd_execution_ids']=[r['key'] for r in out['nwd_cases'] if d.execute('select 1 from te_executions where id=?',(r['key'],)).fetchone()]
out['ordinary_nwd_control']=d.execute("select count(*) from v2_ticker_control where ticker='NWD'").fetchone()[0]
out['ordinary_nwd_cases']=d.execute("select count(*) from runtime_v2_cases where ticker='NWD'").fetchone()[0]
out['nwd_executions_latest1000']=d.execute("select count(*) from (select ticker,payload from te_executions order by rowid desc limit 1000) where ticker='NWD' or json_extract(payload,'$.strategy_id')='NWD' or json_extract(payload,'$.case_id') like 'nwd:%'").fetchone()[0]
out['w3_stages']=[dict(r) for r in d.execute('select phase,status,count(*) as n from (select phase,status,accepted_at from runtime_v2_w3_stages order by rowid desc limit 1000) where accepted_at>=? group by phase,status',(since,))]
stages=list(d.execute('select committed_at,accepted_at from (select committed_at,accepted_at from runtime_v2_w3_stages order by rowid desc limit 1000) where accepted_at>=?',(since,)))
out['ordinary_w3_stage_s']=percentile([seconds(r[0],r[1]) for r in stages])
d.close()
d=connect('workspaces/worker-jobs.sqlite3')
out['worker_jobs']=[dict(r) for r in d.execute('select status,count(*) as n from jobs group by status')]
d.close()
out['containers']=[]
for name in subprocess.check_output(['docker','ps','--format','{{.Names}}'],text=True).splitlines():
    if not name.startswith('doxagent'):continue
    r=json.loads(subprocess.check_output(['docker','inspect',name]))[0]
    out['containers'].append({'name':name,'image':r['Image'],'started':r['State']['StartedAt'],
        'restart_count':r['RestartCount'],'oom':r['State'].get('OOMKilled'),
        'health':r['State'].get('Health',{}).get('Status')})
out['stats']=subprocess.check_output(['docker','stats','--no-stream','--format','{{.Name}} {{.CPUPerc}} {{.MemUsage}} {{.PIDs}}'],text=True).splitlines()
out['meminfo']={line.split(':')[0]:line.split(':')[1].strip() for line in Path('/proc/meminfo').read_text().splitlines() if line.split(':')[0] in {'MemAvailable','SwapFree','SwapTotal'}}
out['vmstat']=subprocess.check_output(['vmstat','1','2'],text=True).splitlines()
print(json.dumps(out,ensure_ascii=True,indent=2))
