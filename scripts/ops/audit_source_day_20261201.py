"""Read-only calendar-day acquisition metrics, with explicit sample counts."""
import argparse
import json
import math
import sqlite3
import time
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from doxagent.api_v2.article_samples import select_article_facts_many
from doxagent.v2_read.repository import ReadStore


def summary(values):
    values=sorted(values)
    return {'n':len(values),'mean':sum(values)/len(values) if values else None,
            'p95':values[max(0,math.ceil(.95*len(values))-1)] if values else None}


def period(store, definitions, bindings, end):
    facts=select_article_facts_many(store,[(b['ticker'],b['source_id']) for b in bindings],end,global_only=True)
    grouped=defaultdict(dict)
    for (ticker,sid), rows in facts.items():
        for row in rows:grouped[sid][row['article_key']]=row
    result={}
    for sid in definitions:
        rows=list(grouped[sid].values())
        rt=[r for r in rows if r.get('publish_kind')=='realtime']
        eligible=[r for r in rows if r['eligible']]
        kinds={k:sum(r.get('publish_kind')==k and r.get('global_e2e') is not None for r in rows)
               for k in ['realtime','content_update','capability_resume','legacy_recovery']}
        result[sid]={'processing':summary([r['global_e2e'] for r in rt if r.get('global_e2e') is not None]),
            'publisher_to_bus':summary([r['global_capture'] for r in rt if r.get('global_capture') is not None]),
            'first_body':summary([r['first_body_seconds'] for r in rows if r.get('first_body_seconds') is not None]),
            'body_total':len(eligible),'body_full':sum(r['full'] for r in eligible),
            'body_pending':sum(r.get('pending',False) for r in eligible),'publication_classes':kinds}
    return result


def refresh(db, since, until):
    # Exact arithmetic mean of successive validated unit receipts, weighted by
    # interval count. Shared ticker fanout remains per logical binding; no count
    # here is represented as a physical request or a complete-source AND round.
    rows=db.execute("""WITH per_unit AS (
        SELECT source_id,binding_id,unit,count(DISTINCT json_extract(data_json,'$.listing_received_at')) n,
        min(json_extract(data_json,'$.listing_received_at')) first,
        max(json_extract(data_json,'$.listing_received_at')) last
        FROM cycles INDEXED BY cycles_time
        WHERE dispatch_at>=? AND dispatch_at<? AND status='CAPTURED'
        AND json_extract(data_json,'$.list_validated')=1
        AND json_extract(data_json,'$.required')=1
        GROUP BY source_id,binding_id,unit)
        SELECT source_id,sum(n),sum(max(0,n-1)),
        sum(CASE WHEN n>1 THEN (julianday(last)-julianday(first))*86400 ELSE 0 END)
        FROM per_unit GROUP BY source_id""",(since.isoformat(),until.isoformat())).fetchall()
    return {r[0]:{'validated_receipts':r[1],'gap_samples':r[2],
                 'mean_seconds':r[3]/r[2] if r[2] else None} for r in rows}


def main():
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);args=p.parse_args()
    store=ReadStore('/data/read/active.json')
    with store.connect() as db:
        db.execute('pragma query_only=ON')
        definitions={r[0]:json.loads(r[1]) for r in db.execute("select id,payload from object_current where kind='native:source_definitions'")}
        definitions={k:v for k,v in definitions.items() if v.get('enabled') and v.get('delivery_mode','production')=='production'}
        bindings=[json.loads(r[0]) for r in db.execute("select payload from object_current where kind='native:ticker_source_bindings'")]
        bindings=[b for b in bindings if b['source_id'] in definitions]
    out={'as_of':datetime.now(UTC).isoformat(),'sources':{s:{'name':v['display_name'],'interval':v['default_polling_config']['target_interval_seconds']} for s,v in definitions.items()},'periods':{}}
    # The request's "today" is November 30, even if repairs pass midnight.
    for day,end in [('2026-11-30',datetime(2026,11,30,16,tzinfo=UTC)),('2026-11-27',datetime(2026,11,27,16,tzinfo=UTC))]:
        start=time.monotonic()
        with store.connect() as db:
            db.execute('pragma query_only=ON');db.set_progress_handler(lambda:int(time.monotonic()-start>75),10000)
            # Reuse the bounded query against this explicitly read-only connection.
            class BoundedStore:
                def connect(self):
                    from contextlib import nullcontext
                    return nullcontext(db)
            values=period(BoundedStore(),definitions,bindings,end)
        acq=sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro',uri=True)
        start=time.monotonic();acq.set_progress_handler(lambda:int(time.monotonic()-start>45),10000)
        try:rounds=refresh(acq,end-timedelta(days=1),end)
        except sqlite3.OperationalError as exc:rounds={};out.setdefault('limitations',[]).append(day+':refresh '+str(exc))
        finally:acq.close()
        for sid,value in values.items():value['refresh_unit']=rounds.get(sid,{'validated_receipts':0,'gap_samples':0,'mean_seconds':None})
        out['periods'][day]={'since':(end-timedelta(days=1)).isoformat(),'until':end.isoformat(),'metrics':values}
        Path(args.output).write_text(json.dumps(out,indent=2));print('period_completed',day,flush=True)
    out['completed_at']=datetime.now(UTC).isoformat();Path(args.output).write_text(json.dumps(out,indent=2));print('completed',len(definitions),flush=True)


if __name__=='__main__':main()
