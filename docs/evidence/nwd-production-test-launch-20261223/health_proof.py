import datetime as dt
import json
import re
import sqlite3
import subprocess

out={'at':dt.datetime.now(dt.timezone.utc).isoformat(),'logs':{}}
for role in ['v2-scheduler','v2-delivery','v2-executor']:
    name='doxagent-v2-'+role+'-1'
    raw=subprocess.run(['docker','logs','--timestamps','--since','2026-12-22T18:04:00Z',name],capture_output=True,text=True)
    lines=(raw.stdout+raw.stderr).splitlines()
    out['logs'][role]={'lines':len(lines),'database_locked':sum('database is locked' in l for l in lines),
        'nwd_exceptions':sum(('NWD' in l or 'nwd' in l) and (' ERROR ' in l or 'root warm-up failed' in l) for l in lines),
        'tracebacks':sum('Traceback' in l for l in lines),
        'transaction_over_1s':[l[:500] for l in lines if 'runtime_transaction' in l and any(int(v)>1000 for v in re.findall(r'(?:elapsed_ms|wait_ms|hold_ms)=(\d+)',l))][:20]}
code='''import urllib.request,urllib.error,json
out={}
for url in ['http://127.0.0.1:8000/healthz','http://127.0.0.1:8000/api/doxagent/v2/strategies/nwd']:
    try:r=urllib.request.urlopen(url,timeout=5);out[url]=r.status
    except urllib.error.HTTPError as e:out[url]=e.code
print(json.dumps(out))
'''
out['http']=json.loads(subprocess.check_output(['docker','exec','doxagent-v2-v2-api-1','python','-c',code]))
for route in ['/strategies/nwd','/healthz']:
    r=subprocess.run(['docker','exec','doxagent-v2-v2-web-1','wget','-q','-T','5','-O','-', 'http://127.0.0.1'+route],capture_output=True)
    out['http']['web'+route]={'exit':r.returncode,'bytes':len(r.stdout),'html':b'<html' in r.stdout.lower()}
d=sqlite3.connect('file:/var/lib/docker/volumes/doxagent-v2_v2-data/_data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=1)
out['unsettled_attempts']=d.execute("select count(*) from te_attempts where state not in ('SETTLED','NOT_SENT')").fetchone()[0]
out['nwd_roots']=d.execute("select key,payload from runtime_values where namespace='nwd_roots'").fetchall()
out['nwd_indexes']=d.execute("select name from sqlite_master where type='index' and name like 'nwd%' ").fetchall()
out['primary_key_plan']=d.execute("explain query plan select key from runtime_values where namespace='nwd_cases' and json_extract(payload,'$.status')='W4N_PENDING'").fetchall()
print(json.dumps(out,ensure_ascii=True,indent=2))
