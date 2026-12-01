"""Bounded read-only calendar cohort and observation-window business metrics."""
import argparse
import json
import math
import sqlite3
import time
from datetime import UTC,datetime,timedelta
from collections import Counter
from pathlib import Path
from doxagent.api_v2.article_samples import select_article_facts_many
from doxagent.v2_read.repository import ReadStore

def stats(values):
    v=sorted(values)
    return {'n':len(v),'mean':sum(v)/len(v) if v else None,'p95':v[math.ceil(.95*len(v))-1] if v else None}

def main():
    p=argparse.ArgumentParser();p.add_argument('--since',required=True);p.add_argument('--until',required=True);p.add_argument('--output',type=Path,required=True);args=p.parse_args()
    since=datetime.fromisoformat(args.since);until=datetime.fromisoformat(args.until)
    if until>datetime.now(UTC):raise ValueError('Observation has not completed')
    store=ReadStore('/data/read/active.json')
    start=time.monotonic()
    with store.connect() as db:
        db.execute('pragma query_only=ON');db.set_progress_handler(lambda:int(time.monotonic()-start>75),10000)
        defs={r[0]:json.loads(r[1]) for r in db.execute("select id,payload from object_current where kind='native:source_definitions'")}
        defs={s:d for s,d in defs.items() if d.get('enabled') and d.get('delivery_mode','production')=='production'}
        bindings=[json.loads(r[0]) for r in db.execute("select payload from object_current where kind='native:ticker_source_bindings'")]
        pairs=[(b['ticker'],b['source_id']) for b in bindings if b['source_id'] in defs]
        facts=select_article_facts_many(store,pairs,until,db=db,global_only=True)
        grouped={s:{} for s in defs}
        for (_,sid),rows in facts.items():
            for r in rows:grouped[sid][r['article_key']]=r
        out={'since':args.since,'until':args.until,'snapshot_at':datetime.now(UTC).isoformat(),'sources':{}}
        for sid,definition in defs.items():
            rows=list(grouped[sid].values())
            rt=[r for r in rows if r.get('publish_kind')=='realtime' and r.get('global_published') and since<=r['global_published']<=until]
            cohort=[r for r in rows if since<=r['found']<=until]
            eligible=[r for r in cohort if r['eligible']]
            slow=sorted((r for r in rt if r.get('global_e2e') is not None),key=lambda r:r['global_e2e'],reverse=True)[:2]
            cases=[]
            for r in slow:
                body=db.execute("select payload from object_current indexed by current_identity where kind='native:article_body_results' and ticker='' and id=?",(r['article_key'],)).fetchone()
                b=json.loads(body[0]) if body else {}
                cases.append({'article_key':r['article_key'],'found':r['found'].isoformat(),'published':r['global_published'].isoformat(),
                    'e2e':r['global_e2e'],'url':b.get('url'),'initial_result_at':b.get('initial_result_at'),'acquired_at':b.get('acquired_at'),
                    'first_body_basis':r.get('first_body_basis'),'last_error':b.get('last_error')})
            out['sources'][sid]={'name':definition['display_name'],'target_interval':definition['default_polling_config']['target_interval_seconds'],
                'processing':stats([r['global_e2e'] for r in rt if r.get('global_e2e') is not None]),
                'publisher_to_publication':stats([r['global_capture'] for r in rt if r.get('global_capture') is not None]),
                'first_body':stats([r['first_body_seconds'] for r in cohort if r.get('first_body_seconds') is not None]),
                'body_timing_basis':dict(Counter(r.get('first_body_basis','unknown') for r in cohort)),
                'body_total':len(eligible),'body_full':sum(r['full'] for r in eligible),'body_pending':sum(r.get('pending',False) for r in eligible),
                'slow_cases':cases}
    args.output.write_text(json.dumps(out,indent=2));print(json.dumps({'sources':len(defs),'since':args.since,'until':args.until}))

if __name__=='__main__':main()
