"""Bounded read-only initial article cohort; no replay or publication."""
import collections,datetime,json,math,sqlite3,sys
from doxagent.settings import DoxAgentSettings
from doxagent.v2_read.native_content import NativeContent

def stamp(v):return datetime.datetime.fromisoformat(v.replace('Z','+00:00')) if v else None
def stats(a):
 return {'n':len(a),'mean':sum(a)/len(a),'p95':sorted(a)[math.ceil(.95*len(a))-1]} if a else {'n':0,'mean':None,'p95':None}

s=DoxAgentSettings();d=sqlite3.connect('file:'+str(s.message_bus_v2_sqlite_path)+'?mode=ro',uri=True)
d.row_factory=sqlite3.Row;d.execute('pragma query_only=on')
codec=NativeContent(s.message_bus_v2_sqlite_path);codec.definition_connection=d
rows=d.execute("select article_key,source_id,input_ref,first_seen_at,initial_request_at,initial_result_at,initial_outcome,outcome,state from live_articles indexed by live_article_observed where first_seen_at>=? and first_seen_at<? order by first_seen_at limit 1001",(sys.argv[1],sys.argv[2])).fetchall()
out={}
for row in rows[:1000]:
 sid=row['source_id'];v=out.setdefault(sid,{'articles':0,'outcomes':collections.Counter(),'initial_outcomes':collections.Counter(),'initial_body_seconds':[], 'body_queue_seconds':[], 'publish_to_bus_seconds':[], 'discovery_to_bus_seconds':[], 'date_or_unknown_precision':0,'decode_missing':0,'published_articles':0,'preacquired':0})
 v['articles']+=1;v['outcomes'][row['outcome'] or row['state']]+=1;v['initial_outcomes'][row['initial_outcome'] or 'PENDING_OR_NATIVE']+=1
 seen=stamp(row['first_seen_at']);req=stamp(row['initial_request_at']);done=stamp(row['initial_result_at'])
 if req and done and done>=req:v['initial_body_seconds'].append((done-req).total_seconds())
 if req and req>=seen:v['body_queue_seconds'].append((req-seen).total_seconds())
 elif req:v['preacquired']+=1
 delivery=d.execute("select min(consumable_at) first from live_deliveries where article_key=? and first_publish_kind='realtime' and bootstrap=0 and state='PUBLISHED'",(row['article_key'],)).fetchone()['first']
 if not delivery:continue
 delivered=stamp(delivery);v['published_articles']+=1;v['discovery_to_bus_seconds'].append((delivered-seen).total_seconds())
 try:
  raw=codec.decode(codec.decode(json.loads(row['input_ref'])))
  basis=raw.get('publication_time_basis');precision=raw.get('metadata',{}).get('publication_time_precision')
  if basis!='EXACT' or precision in ['day','date','unknown']:
   v['date_or_unknown_precision']+=1;continue
  published=stamp(raw.get('published_at'))
  if published and 0<=(seen-published).total_seconds()<=1800:
   v['publish_to_bus_seconds'].append((delivered-published).total_seconds())
 except Exception:
  v['decode_missing']+=1
for v in out.values():
 v['outcomes']=dict(v['outcomes']);v['initial_outcomes']=dict(v['initial_outcomes'])
 for k in ['initial_body_seconds','body_queue_seconds','publish_to_bus_seconds','discovery_to_bus_seconds']:v[k]=stats(v[k])
print(json.dumps({'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'since':sys.argv[1],'until':sys.argv[2], 'truncated':len(rows)>1000,'cohort':'live_articles initial owner source, first realtime non-bootstrap publication only','sources':out}))
