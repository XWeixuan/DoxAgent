import bisect,collections,gzip,json,math,pathlib,statistics
root=pathlib.Path(__file__).resolve().parent
p=json.load(gzip.open(root/'raw.json.gz','rt',encoding='utf8'))
events=collections.defaultdict(list)
for e in p['events']:events[e[3]].append(e)
def valid(b):return all(b.get(k,0)>0 for k in ['bid','ask','bid_size','ask_size']) and b['bid']<=b['ask'] and not b.get('bid_pending') and not b.get('ask_pending') and b.get('halted') not in [1,2]
def pair(b):return (b['bid'],b['ask'])
def stats(x):
 x=sorted(x)
 return dict(n=len(x),median=statistics.median(x),p95=x[min(len(x)-1,int(len(x)*.95))],maximum=max(x),minimum=min(x)) if x else dict(n=0)
def latest(es,t):
 i=bisect.bisect_right([x[0] for x in es],t)-1
 return es[i][4] if i>=0 else {}
out={'start':p['start'],'end':p['end'],'error':p['error'],'errors':p['errors'],'resources':{k:p[k] for k in ['cpu_seconds','max_rss_kib','dropped','active_after_cleanup','reader_alive_after_cleanup']},'symbols':[],'refresh':[]}
for rnd in p['rounds']:
 for symbol,ids in rnd['ids'].items():
  l=[e for e in events[ids['l1']] if e[2]=='l1'];tb=events[ids['tbt']];lt=[x[0] for x in l];tt=[x[0] for x in tb]
  counts=collections.Counter();episodes=[];old=False;episode=0;mis=False;misbegin=0;misdur=[];div=[]
  t=rnd['start']+10;end=rnd.get('end',max(tt or lt or [t]))
  while t<end:
   li=bisect.bisect_right(lt,t)-1;ti=bisect.bisect_right(tt,t)-1
   b=l[li][4] if li>=0 else {};c=tb[ti][4] if ti>=0 else {}
   if valid(b) and valid(c) and p['types'].get(str(ids['l1']))==1:
    counts['paired_50ms_bins']+=1;same=pair(b)==pair(c);counts['price_equal_bins']+=same
    counts['full_book_equal_bins']+=same and b['bid_size']==c['bid_size'] and b['ask_size']==c['ask_size']
    age=max(t-b.get('bid_received',t),t-b.get('ask_received',t));stale=age>5
    if stale:
     counts['over5_bins']+=1;counts['over5_price_equal_bins']+=same;counts['over5_full_book_equal_bins']+=same and b['bid_size']==c['bid_size'] and b['ask_size']==c['ask_size']
     if not old:episode=t
    if old and not stale:episodes.append(t-episode)
    old=stale
    if not same:
     if not mis:misbegin=t
     div.append(max(abs(b['bid']-c['bid'])/c['bid'],abs(b['ask']-c['ask'])/c['ask'])*10000)
    elif mis:misdur.append(t-misbegin)
    mis=not same
   else:counts['excluded_bins']+=1
   t+=.05
  if old:episodes.append(end-episode)
  if mis:misdur.append(end-misbegin)
  lc=[];prev=None
  for e in l:
   if valid(e[4]) and pair(e[4])!=prev:lc.append((e[0],pair(e[4])));prev=pair(e[4])
  tc=[];prev=None;maxjump=0
  for e in tb:
   if valid(e[4]) and pair(e[4])!=prev:
    if prev:maxjump=max(maxjump,abs(sum(pair(e[4]))/sum(prev)-1)*10000)
    tc.append((e[0],pair(e[4])));prev=pair(e[4])
  lags=[];unmatched=0;short=0;already=0;ambiguous=0
  for i,(t,bk) in enumerate(tc[1:],1):
   until=tc[i+1][0] if i+1<len(tc) else end
   if until-t<.5:short+=1;continue
   prior=bisect.bisect_right([x[0] for x in lc],t)-1
   old=tc[i-1][1]
   matches=[lc[j][0]-t for j in range(1,len(lc)) if -1<=lc[j][0]-t<=min(2,until-t) and lc[j][1]==bk and lc[j-1][1]==old]
   if len(matches)==1:lags.append(matches[0]*1000)
   elif len(matches)>1:ambiguous+=1
   elif prior>=0 and lc[prior][1]==bk:already+=1
   else:unmatched+=1
  out['symbols'].append(dict(symbol=symbol,group=rnd['group'],seconds=end-rnd['start'],l1_events=len(l),tbt_events=len(tb),type=p['types'].get(str(ids['l1'])),counts=dict(counts),over5_episodes_seconds=stats(episodes),mismatch_episode_seconds=stats(misdur),price_divergence_bps=stats(div),relative_callback_lag_ms=stats(lags),sustained_unmatched_changes=unmatched,short_dwell_changes=short,tbt_price_changes=max(0,len(tc)-1),max_tbt_mid_jump_bps=maxjump))
for r in p['refreshes']:
 es=[e for e in events[r['id']] if e[2]=='l1' and valid(e[4])]
 first=es[0] if es else None
 v=dict(symbol=r['symbol'],group=r['group'],type=p['types'].get(str(r['id'])),first_valid_ms=(first[0]-r['start'])*1000 if first else None)
 b=r['before'];v['baseline_any_side_over5_at_start']=valid(b) and max(r['start']-b.get('bid_received',r['start']),r['start']-b.get('ask_received',r['start']))>5
 if first:
  reference=latest(events[r['tbt_id']],first[0]);baseline=latest(events[r['resident_id']],first[0]);fresh=first[4]
  v.update(reference_valid=valid(reference),baseline_valid=valid(baseline),fresh_price_equal_reference=valid(reference) and pair(fresh)==pair(reference),baseline_price_equal_reference=valid(reference) and valid(baseline) and pair(baseline)==pair(reference),fresh_equal_baseline=valid(baseline) and pair(fresh)==pair(baseline),fresh_full_book_equal_reference=valid(reference) and fresh['bid_size']==reference['bid_size'] and fresh['ask_size']==reference['ask_size'] and pair(fresh)==pair(reference))
 out['refresh'].append(v)
(root/'summary.json').write_text(json.dumps(out,indent=2),encoding='utf8')
print(json.dumps(out,indent=2))
