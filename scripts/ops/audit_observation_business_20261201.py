"""Passive source-deduplicated business receipts for a completed observation."""
import argparse
import json
import math
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from doxagent.api_v2.article_samples import select_article_facts_many
from doxagent.v2_read.repository import ReadStore


def stats(values):
    a=sorted(values)
    return {'n':len(a),'mean':sum(a)/len(a) if a else None,'p95':a[math.ceil(.95*len(a))-1] if a else None}


def main():
    p=argparse.ArgumentParser();p.add_argument('--since',required=True);p.add_argument('--until',required=True);p.add_argument('--output',required=True);a=p.parse_args()
    since=datetime.fromisoformat(a.since);until=datetime.fromisoformat(a.until);store=ReadStore('/data/read/active.json')
    with store.connect() as db:
        db.execute('pragma query_only=ON');began=time.monotonic();db.set_progress_handler(lambda:int(time.monotonic()-began>75),10000)
        sources={r[0]:json.loads(r[1]) for r in db.execute("select id,payload from object_current where kind='native:source_definitions'")}
        sources={k:v for k,v in sources.items() if v.get('enabled') and v.get('delivery_mode','production')=='production'}
        bindings=[json.loads(r[0]) for r in db.execute("select payload from object_current where kind='native:ticker_source_bindings'")]
        facts=select_article_facts_many(store,[(b['ticker'],b['source_id']) for b in bindings if b['source_id'] in sources],until,global_only=True,db=db)
        unique=defaultdict(dict)
        for (_,sid),rows in facts.items():
            for row in rows:unique[sid][row['article_key']]=row
        result={}
        for sid in sources:
            rows=list(unique[sid].values())
            published=[r for r in rows if r.get('global_published') and since<=r['global_published']<=until]
            realtime=[r for r in published if r['publish_kind']=='realtime']
            eligible=[r for r in rows if r['eligible'] and since<=r['found']<=until]
            initial=[]
            for b in db.execute("select payload from object_current indexed by source_article_completed where kind='native:article_body_results' and source_id=? and julianday(json_extract(payload,'$.initial_result_at'))>=julianday(?) and julianday(json_extract(payload,'$.initial_result_at'))<=julianday(?)",(sid,a.since,a.until)):
                value=json.loads(b[0]);ready=value.get('first_observed_at');end=value.get('initial_result_at')
                if ready and end:initial.append((datetime.fromisoformat(end)-datetime.fromisoformat(ready)).total_seconds())
            result[sid]={'processing':stats([r['global_e2e'] for r in realtime if r.get('global_e2e') is not None]),
                'publisher_to_bus':stats([r['global_capture'] for r in realtime if r.get('global_capture') is not None]),
                'first_body_results':stats(initial),'body_total':len(eligible),'body_full':sum(r['full'] for r in eligible),
                'body_pending':sum(r.get('pending',False) for r in eligible),
                'publication_classes':{k:sum(r['publish_kind']==k for r in published) for k in ['realtime','content_update','capability_resume','legacy_recovery']}}
    output={'since':a.since,'until':a.until,'queried_at':datetime.now(UTC).isoformat(),'sources':result}
    Path(a.output).write_text(json.dumps(output,indent=2));print(json.dumps({'realtime':sum(x['processing']['n'] for x in result.values()),'body_full':sum(x['body_full'] for x in result.values()),'body_total':sum(x['body_total'] for x in result.values())}))


if __name__=='__main__':main()
