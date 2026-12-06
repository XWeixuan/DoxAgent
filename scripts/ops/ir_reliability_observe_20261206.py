"""One bounded read-only IR observation. No background monitor or DB writes."""
import argparse
import collections
import datetime as dt
import json
import math
import sqlite3
import time
from pathlib import Path


def stats(values):
    a = sorted(values)
    return {'n': len(a), 'mean': round(sum(a)/len(a), 3), 'p95': round(a[math.ceil(.95*len(a))-1], 3),
            'max': round(a[-1], 3)} if a else None


def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.collection_plane.observability import states_from_heads
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--minutes',type=float,default=10)
    parser.add_argument('--until',help='Optional fixed ISO-8601 window end, never in the future')
    args=parser.parse_args()
    if not 0 < args.minutes <= 35:raise ValueError('Use a window within 35 minutes')
    observed=dt.datetime.now(dt.timezone.utc)
    end=dt.datetime.fromisoformat(args.until.replace('Z','+00:00')) if args.until else observed
    if end.tzinfo is None or end>observed:raise ValueError('Window end must be timezone-aware and not in the future')
    start=end-dt.timedelta(minutes=args.minutes)
    base=Path(DoxAgentSettings().message_bus_v2_sqlite_path)
    db=sqlite3.connect((base.parent/'acquisition.sqlite3').as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row;db.execute('pragma query_only=on')
    timer=[time.monotonic()];db.set_progress_handler(lambda:int(time.monotonic()-timer[0]>8),10000)
    units=db.execute("select binding_id,ticker,unit,required,head_json from units where source_id='corporate_ir_press_releases' order by ticker,unit").fetchall()
    rows=[]
    for unit in units:
        timer[0]=time.monotonic();head=json.loads(unit['head_json']);ep=head.get('ir_endpoint',{})
        out={'ticker':unit['ticker'],'unit':unit['unit'],'required':unit['required'],
             'status':ep.get('status'),'target':head.get('coverage_plan',{}).get('interval'),
             'http_status':ep.get('http_status'),'consecutive_failures':ep.get('consecutive_failures'),
             'error_code':head.get('last_error_code'),'error':head.get('last_error_message'),
             'last_success':head.get('last_success_at'),'race':head.get('race_observation')}
        receipts=[];physical=set();counts=collections.Counter()
        found=db.execute("select status,data_json from cycles indexed by cycles_unit_time where binding_id=? and unit=? and dispatch_at>=? and dispatch_at<? and status!='SCHEDULE' order by dispatch_at",
                         (unit['binding_id'],unit['unit'],start.isoformat(),end.isoformat())).fetchall()
        for row in found:
            counts[row['status']]+=1;data=json.loads(row['data_json'])
            if data.get('physical_run_id'):physical.add(data['physical_run_id'])
            if row['status']=='CAPTURED' and data.get('listing_received_at'):
                receipts.append(dt.datetime.fromisoformat(data['listing_received_at'].replace('Z','+00:00')))
        receipts=sorted(set(receipts));out['counts']=dict(counts)
        out['valid_gaps']=stats([(b-a).total_seconds() for a,b in zip(receipts,receipts[1:])])
        status=collections.Counter();sent=0
        for key in physical:
            proof=db.execute('select requests_json from physical_cycles where run_id=?',(key,)).fetchone()
            if proof:
                for request in json.loads(proof[0]):
                    if request.get('role','listing')!='listing':continue
                    sent+=1;status[str(request.get('status_code'))]+=1
        out['listing_wire_statuses']=dict(status);out['listing_wire_count']=sent;rows.append(out)
    bus=sqlite3.connect(base.as_uri()+'?mode=ro',uri=True);bus.execute('pragma query_only=on')
    version=bus.execute("select version from source_definitions where source_id='corporate_ir_press_releases'").fetchone()[0]
    result={'at':end.isoformat(),'observed_at':observed.isoformat(),'start':start.isoformat(),'source_version':version,
            'active':sum(r['required']==1 for r in rows),
            'healthy':sum(r['required']==1 and r['status']=='succeeded' for r in rows),
            'failed':sum(r['required']==1 and r['status']=='failed' for r in rows),
            'bindings':states_from_heads(units,end.isoformat()),'units':rows}
    print(json.dumps(result))


if __name__=='__main__':main()
