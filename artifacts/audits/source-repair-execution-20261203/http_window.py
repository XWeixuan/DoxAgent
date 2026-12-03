import collections,datetime,json,math,sqlite3,sys
start=sys.argv[1];end=sys.argv[2] if len(sys.argv)>2 else '9999'
d=sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro',uri=True)
d.execute('pragma query_only=on');d.row_factory=sqlite3.Row
sources=['canary_media','ans_nuclear_newswire','cointelegraph_crypto','nist_news','finnhub_company_news','shephard_uncrewed','taiho_press_releases','corporate_ir_press_releases','investing_ticker_news','financial_times_massive','prnewswire_massive','businesswire_massive','globenewswire_massive','access_newswire_massive','tmx_newsfile_massive','google_news_search_rss','quantum_zeitgeist','ibkr_news','investorshub_ticker_news','doe_critical_minerals','barrons_ticker_news','spglobal_metals_mining','bloomberg_massive']
def stats(a):return {'n':len(a),'mean':sum(a)/len(a),'p95':sorted(a)[math.ceil(.95*len(a))-1]} if a else {'n':0,'mean':None,'p95':None}
out={}
for source in sources:
 rows=d.execute("select ticker,unit,dispatch_at,finished_at,status,reason,data_json from cycles indexed by cycles_time where dispatch_at>=? and dispatch_at<? and source_id=? and status!='SCHEDULE' order by dispatch_at",(start,end,source)).fetchall()
 counts=collections.Counter();phases=collections.defaultdict(list);examples=[];physical=set();nist=[];valid=collections.defaultdict(list)
 for r in rows:
  data=json.loads(r['data_json'])
  if not r['finished_at'] or r['finished_at']>=end:
   counts[('PENDING_AT_CUTOFF',None)]+=1;continue
  counts[(r['status'],r['reason'])]+=1
  if r['status']=='CAPTURED' and data.get('listing_received_at'):
   valid[(r['ticker'],r['unit'])].append(datetime.datetime.fromisoformat(data['listing_received_at']))
  if data.get('physical_run_id'):physical.add(data['physical_run_id'])
  for k,v in data.get('http_timing',{}).items():
   if isinstance(v,(int,float)):phases[k].append(v)
  if r['status']=='FAILED' and len(examples)<8:
   examples.append({'ticker':r['ticker'],'unit':r['unit'],'at':r['dispatch_at'],'reason':r['reason'],'timing':data.get('http_timing')})
  if source=='nist_news' and data.get('physical_run_id'):
   p=d.execute('select requests_json from physical_cycles where run_id=?',(data['physical_run_id'],)).fetchone()
   nist.append({'ticker':r['ticker'],'unit':r['unit'],'at':r['dispatch_at'],'status':r['status'],'requests':json.loads(p[0]) if p else []})
 heads=[]
 for r in d.execute('select ticker,unit,head_json from units where source_id=? and required=1',(source,)):
  h=json.loads(r['head_json']);heads.append({'ticker':r['ticker'],'unit':r['unit'],**{k:h.get(k) for k in ['status','last_success_at','last_attempt_at','last_error_code','last_latency_ms']}})
 out[source]={'counts':[{'status':k[0],'reason':k[1],'n':v} for k,v in counts.items()],
  'physical_runs':len(physical),'heads':heads,'examples':examples,
  'timing':{k:{'n':len(v),'mean':sum(v)/len(v),'p95':sorted(v)[math.ceil(.95*len(v))-1]} for k,v in phases.items()}}
 gaps=[];unit_metrics=[]
 for (ticker,unit),a in valid.items():
  a=sorted(set(a));g=[(b-a).total_seconds() for a,b in zip(a,a[1:])];gaps.extend(g)
  unit_metrics.append({'ticker':ticker,'unit':unit,'valid_responses':len(a),'refresh_seconds':stats(g)})
 out[source]['refresh_seconds']=stats(gaps);out[source]['unit_metrics']=unit_metrics
 if source=='nist_news':out[source]['requests']=nist
print(json.dumps({'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'since':start,'until':end,'sources':out}))
