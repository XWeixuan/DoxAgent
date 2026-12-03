import asyncio,collections,json,math,statistics
from doxagent.settings import DoxAgentSettings
from doxagent.site_strategy.repository import SiteStrategyRepository
from doxagent.site_strategy.supervisor_client import ChromeSupervisorClient
from doxagent.site_strategy.schema import utc_now

async def main():
 s=DoxAgentSettings();r=SiteStrategyRepository(s.site_access_sqlite_path,read_only=True)
 rows=r._connection.execute("select category,occurred_at,payload_json from access_events where site_id='investing' and occurred_at>='2026-12-03T14:04:49+00:00' order by occurred_at").fetchall()
 counts=collections.Counter();risks=[];times=collections.defaultdict(list);bounds={}
 for cat,at,raw in rows:
  p=json.loads(raw);i=p.get('identity_id');purpose=p.get('purpose')
  counts[(cat,i,purpose,p.get('disposition'),p.get('reason'))]+=1
  if cat=='ACCESS_RESULT':
   bounds.setdefault(i,{'first':at})['last']=at
   if p.get('network_ms') is not None:times[i].append(p['network_ms'])
  if p.get('status_code')==429 or p.get('reason_code')=='http_429':risks.append({'at':at,'category':cat,'data':p})
 supervisor=ChromeSupervisorClient(s.site_access_chrome_supervisor_socket,owner_id='cold-snapshot')
 browsers={}
 for i in ['public-markets-nl','investing-backup','investing-cold-1','investing-cold-2']:
  x=await supervisor.status(i);browsers[i]={k:x.get(k) for k in ['running','instance_id','pid','generation']}
 print(json.dumps({'at':utc_now().isoformat(),'counts':[{'key':list(k),'n':v} for k,v in counts.items()],
  'bounds':bounds,'rate_limits':risks,'network_ms':{i:{'n':len(a),'mean':statistics.mean(a),'p95':sorted(a)[math.ceil(.95*len(a))-1]} for i,a in times.items()},'browsers':browsers}))
asyncio.run(main())
