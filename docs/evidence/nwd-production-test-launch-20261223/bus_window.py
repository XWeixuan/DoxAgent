import datetime as dt
import json
import sqlite3
import sys
import time

since,until=sys.argv[1:3]
d=sqlite3.connect('file:/var/lib/docker/volumes/doxagent-v2_v2-data/_data/bus/bus.sqlite3?mode=ro',uri=True,timeout=1)
d.row_factory=sqlite3.Row
deadline=time.monotonic()+10
d.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
rows=[dict(r) for r in d.execute('select ticker,created_at,initial_decision_at,first_discovered_at,consumable_at from live_deliveries where julianday(created_at)>=julianday(?) and julianday(created_at)<julianday(?) limit 10001',(since,until))]
assert len(rows)<10001
def delta(a,b):
    if a and b:return (dt.datetime.fromisoformat(a)-dt.datetime.fromisoformat(b)).total_seconds()
def stats(values):
    v=sorted(x for x in values if x is not None and x>=0)
    return {'n':len(v),'p50':v[len(v)//2] if v else None,'p95':v[min(len(v)-1,int(len(v)*.95))] if v else None,'max':max(v) if v else None}
out={'since':since,'until':until,'clock_comparison':'julianday normalizes offsets','modes':{}}
for mode in ['ordinary','nwd']:
    sample=[r for r in rows if (r['ticker']=='NWD')==(mode=='nwd')]
    out['modes'][mode]={'records':len(sample),'decision_s':stats([delta(r['initial_decision_at'],r['created_at']) for r in sample]),'discovery_to_consumable_s':stats([delta(r['consumable_at'],r['first_discovered_at']) for r in sample])}
print(json.dumps(out,indent=2))
