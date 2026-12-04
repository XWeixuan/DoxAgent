import json, pathlib, subprocess, time
from datetime import datetime, timezone
ROOT=pathlib.Path(__file__).parent
before=json.loads((ROOT/'before.json').read_bytes());after=before['max_sequence']
started=time.monotonic();deadline=started+1200;next_sample=started;n=0;seen=set()
(ROOT/'window.json').write_text(json.dumps(dict(started_at=datetime.now(timezone.utc).isoformat(),seconds=1200,after=after)),encoding='utf8')
while True:
    now=time.monotonic()
    if now>=next_sample or now>=deadline:
        cmd=['ssh','-o','BatchMode=yes','-o','ProxyCommand=none','doxagent-sg','sudo -n python3 /home/ubuntu/w3-lean-build-20261204/observe.py --after '+str(after)]
        r=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
        if r.returncode:
            (ROOT/('snapshot-%02d.error.txt'%n)).write_bytes(r.stderr)
            print(json.dumps(dict(sample=n,error=True)),flush=True)
        else:
            v=json.loads(r.stdout);v['elapsed_seconds']=time.monotonic()-started
            (ROOT/('snapshot-%02d.json'%n)).write_text(json.dumps(v,ensure_ascii=False),encoding='utf8')
            jobs=[dict(sequence=j['sequence'],phase=j['phase'],status=j['status'],case_id=j.get('case_id'),model=j.get('model'),harness=j.get('harness')) for j in v['jobs'] if j['id'] not in seen or j['status'] in ('queued','running')]
            seen.update(j['id'] for j in v['jobs'] if j['status'] not in ('queued','running'))
            print(json.dumps(dict(sample=n,elapsed=round(v['elapsed_seconds']),ready=v.get('readiness',{}).get('ready'),profiles=v.get('readiness',{}).get('profiles'),jobs=jobs,roles=v['roles'])),flush=True)
        n+=1;next_sample=started+n*120
        if time.monotonic()>=deadline:break
    time.sleep(min(60,max(.1,min(next_sample,deadline)-time.monotonic())))
print('OBSERVATION_WINDOW_COMPLETE',flush=True)
