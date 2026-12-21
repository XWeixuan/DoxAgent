"""Bounded read-only before/after snapshots; no models, requests or mutations."""
import argparse
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

parser=argparse.ArgumentParser()
parser.add_argument('--since')
parser.add_argument('--until')
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
until=args.until or datetime.now(timezone.utc).isoformat()
since=args.since or (datetime.fromisoformat(until)-timedelta(minutes=20)).isoformat()
code=r'''
import json,sqlite3,time
from datetime import datetime,timezone
from doxagent.v2_read.native_content import NativeContent
SINCE,UNTIL=BOUNDS
c=sqlite3.connect('file:/data/bus/bus.sqlite3?mode=ro',uri=True,timeout=.2)
c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');native=NativeContent('/data/bus/bus.sqlite3')
out={'at':datetime.now(timezone.utc).isoformat(),'since':SINCE,'until':UNTIL,'queries':[],'articles':[]}
for source in ['corporate_ir_press_releases','sec_edgar','sec_latest_filings','ibkr_news','ibkr_broadtape_press','synoptic_prnewswire','globenewswire_massive','prnewswire_massive']:
 start=time.monotonic();c.set_progress_handler(lambda:int(time.monotonic()-start>.5),1000)
 try:
  rows=c.execute('SELECT article_key,source_id,first_seen_at,input_revision,input_ref,state,outcome,first_task_at,initial_task_at,initial_fetch_at,initial_result_at,initial_outcome,initial_request_at FROM live_articles INDEXED BY live_article_observed WHERE first_seen_at>=? AND first_seen_at<? AND source_id=? ORDER BY first_seen_at DESC LIMIT 80',(SINCE,UNTIL,source)).fetchall()
 except sqlite3.OperationalError as e:
  out['queries'].append({'source':source,'error':str(e)});continue
 finally:c.set_progress_handler(None,0)
 out['queries'].append({'source':source,'seconds':time.monotonic()-start,'n':len(rows),'limited':len(rows)==80})
 for r in rows:
  row=dict(r);message=native.decode(json.loads(row.pop('input_ref')));metadata=message.get('metadata') or {};raw=native.decode(message.get('raw_payload') or {})
  row.update(trace=metadata.get('pipeline_trace') or {},received_at=metadata.get('acquisition_received_at'),sdk=raw.get('sdk_body') or {},basis=message.get('publication_time_basis'))
  start=time.monotonic();c.set_progress_handler(lambda:int(time.monotonic()-start>.15),1000)
  try:row['deliveries']=[dict(d) for d in c.execute('SELECT ticker,state,consumable_at,first_publish_kind,processing_started_at,processing_input_revision,initial_decision_at,last_error FROM live_deliveries WHERE article_key=? LIMIT 50',(row['article_key'],))]
  except sqlite3.OperationalError as e:row['deliveries_error']=str(e)
  finally:c.set_progress_handler(None,0)
  out['articles'].append(row)
c.close();print(json.dumps(out))
'''.replace('BOUNDS',repr((since,until)))
r=subprocess.run(['ssh','doxagent-sg','sudo -n docker exec -i doxagent-v2-v2-message-bus-1 python -'],input=code.encode(),capture_output=True,check=True)
args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_bytes(r.stdout)
d=json.loads(r.stdout)
print(json.dumps({'at':d['at'],'since':since,'until':until,'queries':d['queries'],'articles':len(d['articles']),'file':str(args.output)}))
