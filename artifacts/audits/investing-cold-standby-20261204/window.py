"""Indexed read-only Investing cycles, including startup and cut-off boundaries."""
import collections
import datetime
import json
import math
import sqlite3
import sys


def metric(a):
    return {'n':len(a),'mean':sum(a)/len(a),'p95':sorted(a)[math.ceil(.95*len(a))-1]} if a else {'n':0,'mean':None,'p95':None}


start=sys.argv[1];end=sys.argv[2] if len(sys.argv)>2 else '9999'
c=sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro',uri=True);c.row_factory=sqlite3.Row;c.execute('pragma query_only=on')
rows=c.execute("select ticker,dispatch_at,finished_at,status,reason,data_json from cycles indexed by cycles_time where dispatch_at>=? and dispatch_at<? and source_id='investing_ticker_news' and status!='SCHEDULE' order by dispatch_at",(start,end)).fetchall()
counts=collections.Counter();tickers=collections.defaultdict(list);failures=[]
for row in rows:
    d=json.loads(row['data_json'])
    if not row['finished_at'] or row['finished_at']>=end:
        counts[('PENDING_AT_CUTOFF',None)]+=1;continue
    counts[(row['status'],row['reason'])]+=1
    if row['status']=='CAPTURED' and d.get('listing_received_at'):
        tickers[row['ticker']].append(datetime.datetime.fromisoformat(d['listing_received_at']))
    elif row['status']=='FAILED':
        failures.append({'ticker':row['ticker'],'at':row['dispatch_at'],'reason':row['reason'],'error':d.get('terminal_error_message')})
out=[];gaps=[]
for ticker,values in tickers.items():
    values=sorted(set(values));delta=[(b-a).total_seconds() for a,b in zip(values,values[1:])];gaps+=delta
    out.append({'ticker':ticker,'valid_responses':len(values),'first':values[0].isoformat(),'last':values[-1].isoformat(),'refresh_seconds':metric(delta)})
print(json.dumps({'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'since':start,'until':end,
    'counts':[{'status':k[0],'reason':k[1],'n':n} for k,n in counts.items()],
    'tickers':out,'refresh_seconds':metric(gaps),'failures':failures}))
