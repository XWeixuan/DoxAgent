"""One-off read-only rollout evidence, never part of the acquisition hot path."""
import argparse
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path

from doxagent.v2_read.repository import ReadStore

if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('--since',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    now=datetime.now(UTC).isoformat()
    if a.since=='now':a.since=now
    with ReadStore('/data/read/active.json').connect() as db:
        db.execute('pragma query_only=ON')
        sources=[json.loads(r[0]) for r in db.execute("select payload from object_current where kind='native:source_definitions'")]
        bindings=[json.loads(r[0]) for r in db.execute("select payload from object_current where kind='native:ticker_source_bindings' and source_id='barrons_ticker_news'")]
    targets={'businesswire_massive','prnewswire_massive','globenewswire_massive','access_newswire_massive',
             'bloomberg_massive','ctee_semiconductor','barrons_ticker_news'}
    c=sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro',uri=True);c.row_factory=sqlite3.Row
    c.execute('pragma query_only=ON');start=time.monotonic();c.set_progress_handler(lambda:int(time.monotonic()-start>15),10000)
    units=[]
    for r in c.execute('select source_id,ticker,binding_id,unit,head_json from units where required=1'):
        if r['source_id'] not in targets:continue
        h=json.loads(r['head_json'])
        units.append({**{k:r[k] for k in ['source_id','ticker','binding_id','unit']},
                      **{k:h.get(k) for k in ['status','last_error_code','last_success_at','last_capture_at']}})
    cycles=[dict(r) for r in c.execute("select source_id,unit,status,reason,count(*) n from cycles indexed by cycles_time where dispatch_at>=? and dispatch_at<=? and status!='SCHEDULE' group by source_id,unit,status,reason",(a.since,now)) if r['source_id'] in targets]
    out={'since':a.since,'at':now,'source_definitions':{s['source_id']:s['adapter_ref'] for s in sources},
         'barrons_bindings':[{'ticker':b['ticker'],'enabled':b['enabled'],'polling':b['polling']} for b in bindings],
         'units':units,'cycles':cycles}
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(out,indent=2))
    press=[u for u in units if u['unit']=='PRESS_HEAD']
    print(json.dumps({'since':a.since,'at':now,'definitions':len(sources),'press_units':len(press),
                      'press_succeeded':sum(u['status']=='succeeded' for u in press)}))
