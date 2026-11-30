"""Bounded passive acceptance; never requests a publisher or changes owner state."""
import argparse
import json
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path


def main():
    p=argparse.ArgumentParser();p.add_argument('--since',required=True);p.add_argument('--output',required=True);a=p.parse_args()
    if a.since == 'now':a.since=datetime.now(UTC).isoformat()
    db=sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro',uri=True);db.row_factory=sqlite3.Row
    db.execute('pragma query_only=ON');started=time.monotonic();db.set_progress_handler(lambda:int(time.monotonic()-started>15),10000)
    now=datetime.now(UTC).isoformat();sources={};focus=[]
    units=db.execute('select source_id,binding_id,ticker,unit,head_json from units where required=1').fetchall()
    for r in units:
        h=json.loads(r['head_json']);s=sources.setdefault(r['source_id'],{'units':0,'succeeded':0,'errors':{},'failed_units':[]})
        s['units']+=1;s['succeeded']+=h.get('status')=='succeeded'
        if h.get('last_error_code'):
            code=h['last_error_code'];s['errors'][code]=s['errors'].get(code,0)+1
            s['failed_units'].append({'binding':r['binding_id'],'unit':r['unit'],'code':code,'detail':h.get('last_error_message'),'last_success_at':h.get('last_success_at')})
        if r['ticker'] in {'SECZ','UAMY','USAR'} or (r['ticker']=='SNOW' and r['source_id']=='investorshub_ticker_news'):
            focus.append({'binding':r['binding_id'],'unit':r['unit'],'status':h.get('status'),'last_capture_at':h.get('last_capture_at'),'last_error_code':h.get('last_error_code')})
    # Covering unit seeks avoid reading all cycle JSON payloads just to count
    # statuses. The current owner emits CAPTURED only with validated list proof.
    counts={};proofs=[]
    for u in units:
        rows=db.execute("select status,count(*) n,count(DISTINCT json_extract(data_json,'$.listing_received_at')) proof_n,min(json_extract(data_json,'$.listing_received_at')) first,max(json_extract(data_json,'$.listing_received_at')) last from cycles indexed by cycles_unit_time where binding_id=? and unit=? and dispatch_at>=? and dispatch_at<=? and status!='SCHEDULE' group by status",(u['binding_id'],u['unit'],a.since,now)).fetchall()
        for row in rows:
            key=(u['source_id'],row['status']);counts[key]=counts.get(key,0)+row['n']
            if row['status']=='CAPTURED':proofs.append({'source_id':u['source_id'],'binding':u['binding_id'],'unit':u['unit'],'n':row['proof_n'],'first':row['first'],'last':row['last']})
    cycles=[{'source_id':s,'status':status,'reason':None,'n':n} for (s,status),n in counts.items()]
    stream=db.execute("select value from meta where key='x_official_stream'").fetchone();x=json.loads(stream[0]) if stream else {}
    result={'since':a.since,'at':now,'elapsed_seconds':(datetime.fromisoformat(now)-datetime.fromisoformat(a.since)).total_seconds(),
            'sources':sources,'cycles':cycles,'proofs':proofs,'focus':focus,'x_stream':{k:x.get(k) for k in ['state','accounts','http_status','received','error','provider_keepalive_at']}}
    Path(a.output).write_text(json.dumps(result,indent=2));print(json.dumps({'since':a.since,'at':now,'elapsed_seconds':result['elapsed_seconds'],'sources':len(sources),'failed':{s:v['errors'] for s,v in sources.items() if v['units']!=v['succeeded']}}))


if __name__=='__main__':main()
