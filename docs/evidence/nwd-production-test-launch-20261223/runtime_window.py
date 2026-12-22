import datetime as dt
import json
import sqlite3
import sys
import time

def stamp(value): return dt.datetime.fromisoformat(value.replace('Z','+00:00'))
until=stamp(sys.argv[1]) if len(sys.argv)>1 else dt.datetime.now(dt.timezone.utc)
since=stamp(sys.argv[2]) if len(sys.argv)>2 else until-dt.timedelta(minutes=20)
d=sqlite3.connect('file:/var/lib/docker/volumes/doxagent-v2_v2-data/_data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=1)
d.row_factory=sqlite3.Row
deadline=time.monotonic()+10
d.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
rows=d.execute("select case_id,ticker,status,created_at,json_extract(payload_json,'$.frozen_inputs.fast_lane') as fast from runtime_v2_w3_cases order by rowid desc limit 1000").fetchall()
out={'since':since.isoformat(),'until':until.isoformat(),'limit':1000,'sampled_rows':len(rows),'modes':{}}
for mode in ['normal','fast']:
    cases=[r for r in rows if since<=stamp(r['created_at'])<until and bool(r['fast'])==(mode=='fast')]
    phases={}
    for r in cases:
        for stage in d.execute('select phase,status,accepted_at,committed_at,error from runtime_v2_w3_stages where case_id=?',(r['case_id'],)):
            item=phases.setdefault(stage['phase'],{'n':0,'status':{},'seconds':[]})
            item['n']+=1
            item['status'][stage['status']]=item['status'].get(stage['status'],0)+1
            if stage['committed_at']:item['seconds'].append((stamp(stage['committed_at'])-stamp(stage['accepted_at'])).total_seconds())
    for phase,item in phases.items():
        values=sorted(item.pop('seconds'))
        item.update(completed=len(values),p50=values[len(values)//2] if values else None,
                    p95=values[min(len(values)-1,int(len(values)*.95))] if values else None)
    out['modes'][mode]={'cases':len(cases),'phases':phases}
print(json.dumps(out,indent=2))
