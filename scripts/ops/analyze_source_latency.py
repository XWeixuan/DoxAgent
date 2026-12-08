"""Local-only aggregation of bounded observe_source_latency.py receipts.

Never opens production databases. Cohorts are newly discovered articles, not all
historical updates; Acquisition distributions describe latest active HEAD polls.
"""
import argparse,json,math
from collections import defaultdict,Counter
from pathlib import Path
from datetime import datetime

def instant(v):
 if not v:return None
 return datetime.fromisoformat(v.replace('Z','+00:00')).timestamp()
def stats(values):
 raw=list(values); values=sorted(v for v in raw if v is not None and v>=0)
 counts={'n':len(values),'missing':sum(v is None for v in raw),'negative':sum(v is not None and v<0 for v in raw)}
 if not values:return counts
 return {**counts,'p50':round(values[math.ceil(len(values)*.5)-1],3),'p95':round(values[math.ceil(len(values)*.95)-1],3),'p99':round(values[math.ceil(len(values)*.99)-1],3),'max':round(values[-1],3)}
def diff(a,b):
 x,y=instant(a),instant(b)
 return None if x is None or y is None else x-y

def bus(data):
 articles=data['articles'];inputs={r['article_key']:r for r in data.get('inputs',[])};published={}
 for d in data['deliveries']:
  if d['consumable_at'] and (d['article_key'] not in published or d['consumable_at']<published[d['article_key']]):published[d['article_key']]=d['consumable_at']
 groups=defaultdict(list)
 for a in articles:groups[a['source_id']].append(a)
 def aggregate(rows):
  rows=[r for r in rows if r['state']!='MERGED']
  out={'articles':len(rows),'initial_outcomes':dict(Counter(r.get('initial_outcome') or 'PENDING' for r in rows)),
       'result_reasons':dict(Counter(r['last_error'] for r in rows if r.get('last_error'))),'published_articles':sum(r['article_key'] in published for r in rows),
       'states':dict(Counter(r['state'] for r in rows)),
       'recovery_wait_articles':sum(bool(r.get('recovery_wait_started_at')) for r in rows),
       'extra_recovery_retries':sum(r.get('recovery_retry_count',0) or 0 for r in rows),
       'admission_deferrals':sum(r.get('admission_deferrals',0) or 0 for r in rows),
       'successful_result_reasons':dict(Counter(r['last_error'] for r in rows if r.get('last_error') and r.get('initial_outcome') in ('FULL','SHORT_FULL')))}
  out['work_kinds']=dict(Counter(r.get('work_kind','UNOBSERVED') for r in rows))
  first_tasks=[r for r in rows if r.get('work_kind') not in ('content_update','recheck','capability_resume')]
  out['first_task_cohort_excluded_updates']=len(rows)-len(first_tasks)
  out['task_to_claim_s']=stats(diff(r['first_fetch_at'],r['first_task_at']) for r in first_tasks)
  out['claim_to_request_s']=stats(diff(r['initial_request_at'],r['first_fetch_at']) for r in first_tasks)
  out['initial_result_precedes_current_task']=sum((diff(r['initial_result_at'],r['first_task_at']) or 0)<0 for r in rows)
  out['first_body_wall_s']=stats(diff(r['initial_result_at'],r['first_task_at']) for r in first_tasks)
  out['body_to_first_stream_s']=stats(diff(published.get(r['article_key']),r['initial_result_at']) for r in rows)
  material={r['article_key']:r for r in rows}
  out['body_to_stream_s']=stats(diff(d['consumable_at'],material[d['article_key']]['initial_result_at']) for d in data['deliveries'] if d['article_key'] in material)
  last={}
  for d in data['deliveries']:
   if d['consumable_at'] and d['article_key'] in material:last[d['article_key']]=max(last.get(d['article_key'],''),d['consumable_at'])
  out['body_to_last_stream_s']=stats(diff(v,material[k]['initial_result_at']) for k,v in last.items())
  out['discovery_to_first_stream_s']=stats(diff(published.get(r['article_key']),r['first_seen_at']) for r in rows)
  out['discovery_to_stream_s']=stats(diff(d['consumable_at'],material[d['article_key']]['first_seen_at']) for d in data['deliveries'] if d['article_key'] in material)
  out['discovery_to_last_stream_s']=stats(diff(v,material[k]['first_seen_at']) for k,v in last.items())
  out['discovery_to_accept_s']=stats(diff(r['first_task_at'],(inputs.get(r['article_key'],{}).get('pipeline_trace')or{}).get('listing_received_at')) for r in first_tasks)
  out['source_to_discovery_s']=stats(diff(r['first_seen_at'],inputs.get(r['article_key'],{}).get('published_at')) for r in rows if inputs.get(r['article_key'],{}).get('publication_time_basis')=='EXACT')
  return out
 return {'since':data['since'],'until':data['until'],'truncated':data.get('truncated',False),
         'overall':aggregate(articles),'sources':{k:aggregate(v) for k,v in groups.items()},'pending':data['pending'],
         'compact_target_states':data.get('compact_target_states',{}),
         'delivery_states':dict(Counter(d['state'] for d in data['deliveries'])),
         'delivery_count':len(data['deliveries'])}

def acq(data):
 groups=defaultdict(list)
 for w in data['works']:
  if w['unit'].startswith('TAIL'):continue
  health=json.loads(w['health_json'])
  # This is a latest-state snapshot, not an event ledger. A fast Work may have
  # completed another poll between the requested cutoff and this DB read.
  if not health.get('last_attempt_at') or health['last_attempt_at'] < data['since']:continue
  groups[w['source_id']].append(health)
 return {'since':data['since'],'until':data['until'],'snapshot_at':data['at'],'sources':{k:{'works':len(v),'statuses':dict(Counter(h.get('status') for h in v)),
  'last_poll_wall_ms':stats(h.get('last_latency_ms') for h in v),'last_poll_admission_ms':stats((h.get('http_timing')or{}).get('http_admission_ms') for h in v),
  'errors':dict(Counter(h.get('last_error_code') for h in v if h.get('last_error_code')))} for k,v in groups.items()},'inbox':len(data['inbox'])}

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('directory');p.add_argument('label');a=p.parse_args();root=Path(a.directory);out={}
 for mode in ['bus','acq']:
  data=json.loads((root/(a.label+'-'+mode+'.json')).read_text(encoding='utf-8'));out[mode]=globals()[mode](data)
 target=root/(a.label+'-analysis.json');target.write_text(json.dumps(out,indent=2),encoding='utf-8')
 print(json.dumps({'label':a.label,'overall':out['bus']['overall'],'sources':list(out['bus']['sources'])}))
