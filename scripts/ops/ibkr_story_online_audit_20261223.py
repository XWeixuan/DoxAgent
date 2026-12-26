"""Bounded post-release facts from new wire rows and per-ticker stream cursors."""
import argparse,json,sqlite3,subprocess
from pathlib import Path
from datetime import datetime,timezone
from doxagent.v2_read.native_content import NativeContent
from doxagent.message_bus_v2.schema import RawMessageInput
from doxagent.message_bus_v2.wire_stories import WireStories
from doxagent.message_bus_v2.body_results import article_key
from doxagent.content_enrichment.native import native_article

p=argparse.ArgumentParser();p.add_argument('--baseline',type=Path,required=True)
p.add_argument('--max-wire-rows',type=int,default=10000);args=p.parse_args()
assert 1 <= args.max_wire_rows <= 10000
baseline=json.loads(args.baseline.read_text(encoding='utf-8-sig'));path=Path('/data/bus/bus.sqlite3');codec=NativeContent(path)
d=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.5);d.row_factory=codec.row;d.execute('PRAGMA query_only=ON')
def load(ref):return codec.decode(codec.decode(json.loads(ref)))
observations=[json.loads(r[0]) for r in d.execute('SELECT payload FROM wire_story_inputs LIMIT ?', (args.max_wire_rows+1,))]
assert len(observations)<=args.max_wire_rows,'Audit exceeds bounded cohort; use a frozen isolated snapshot, never truncate silently'
materials={}
for origin,msg,targets in WireStories.materials(observations):
 w=msg.metadata['wire_material'];key=article_key(msg,origin['source_id'])
 alias=d.execute('SELECT article_key FROM live_origins WHERE origin_key=?',('canonical:'+key,)).fetchone()
 key=alias[0] if alias else key
 a=d.execute('SELECT state,outcome,input_revision,result_ref FROM live_articles WHERE article_key=?',(key,)).fetchone()
 materials[w['identity']]=dict(title=msg.title,complete=w['complete'],parts=len(msg.raw_payload.get('wire_parts') or []),
   body_chars=len(msg.body or ''),native_verified=native_article(msg) is not None,
   article=dict(a) if a else None)
 if a and a['result_ref']:
  result=load(a['result_ref']);materials[w['identity']]['article'].pop('result_ref')
  materials[w['identity']]['article']['body_chars']=len(result.get('body') or '')
streams=[]
for ticker,offset in baseline['stream_cursors'].items():
 rows=d.execute('SELECT stream_item_id,stream_offset,published_at FROM stream_items WHERE ticker=? AND stream_offset>? ORDER BY stream_offset LIMIT 501',(ticker,offset)).fetchall()
 assert len(rows)<=500,'Stream audit window too large; narrow the baseline'
 for r in rows:
  members=[]
  for row in d.execute('SELECT s.data_json FROM stream_members m JOIN standard_messages s USING(standard_message_id) WHERE m.stream_item_id=? ORDER BY m.member_index',(r['stream_item_id'],)):
   v=json.loads(row[0]);wire=v.get('metadata',{}).get('wire_material',{})
   members.append(dict(standard_id=v['standard_message_id'],source_id=v['source_id'],wire_identity=wire.get('identity'),
       body_chars=len(v.get('body') or ''),outcome=v.get('metadata',{}).get('media_enrichment',{}).get('outcome')))
  streams.append(dict(ticker=ticker,**dict(r),members=members))
w=sqlite3.connect('file:/data/workspaces/worker-jobs.sqlite3?mode=ro',uri=True,timeout=.5);w.row_factory=sqlite3.Row
jobs=[dict(r) for r in w.execute("SELECT j.sequence,j.id,j.status,json_extract(j.payload,'$.created_at') created_at,json_extract(j.payload,'$.started_at') started_at,json_extract(j.payload,'$.finished_at') finished_at,json_extract(j.payload,'$.error_code') error_code,coalesce(json_extract(j.request,'$.task_phase'),json_extract(j.payload,'$.resource_receipt.w3_case_phase')) phase,coalesce(json_extract(s.config,'$.profile.inventory_group'),'ordinary') inventory_group FROM jobs j LEFT JOIN w3_ready_slots s ON s.run_id=json_extract(j.payload,'$.run_id') WHERE j.sequence>? ORDER BY j.sequence LIMIT 5001",(baseline['job_sequence'],))]
assert len(jobs)<=5000,'Job audit window too large; narrow the baseline'
w.close();d.close()
print(json.dumps(dict(at=datetime.now(timezone.utc).isoformat(),wire_rows=len(observations),materials=materials,streams=streams,jobs=jobs)))
