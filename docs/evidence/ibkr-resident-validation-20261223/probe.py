"""Temporary quote-only comparison. No account requests or trading methods."""
import collections,gzip,json,os,random,threading,time,resource
from datetime import datetime,timezone
from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract

class App(EWrapper,EClient):
 def __init__(self):
  EClient.__init__(self,self);self.ready=threading.Event();self.events=[];self.errors=[];self.books={};self.types={};self.details={};self.done={};self.kinds={};self.active={};self.dropped=0
 def placeOrder(self,*a,**k):raise AssertionError('TRADING_FORBIDDEN')
 def cancelOrder(self,*a,**k):raise AssertionError('TRADING_FORBIDDEN')
 def reqAccountUpdates(self,*a,**k):raise AssertionError('ACCOUNT_FORBIDDEN')
 def reqPositions(self,*a,**k):raise AssertionError('ACCOUNT_FORBIDDEN')
 def nextValidId(self,n):self.ready.set()
 def error(self,*args,**kw):
  # Current 1053 signature: reqId,errorTime,errorCode,errorString,...
  v=list(args);rid=v[0] if v else kw.get('reqId');code=v[2] if len(v)>=4 else v[1] if len(v)>=3 else kw.get('errorCode');msg=v[3] if len(v)>=4 else v[2] if len(v)>=3 else kw.get('errorString')
  self.errors.append(dict(at=time.time(),request=rid,code=code,message=str(msg)))
 def contractDetails(self,r,d):self.details.setdefault(r,[]).append(d.contract)
 def contractDetailsEnd(self,r):self.done[r].set()
 def marketDataType(self,r,t):self.types[r]=t
 def record(self,kind,r,extra=None):
  if len(self.events)>=250000:self.dropped+=1;return
  self.events.append([time.monotonic(),time.time(),kind,r,dict(self.books.get(r,{})),extra])
 def tickPrice(self,r,t,p,a):
  if t not in (1,2):return
  b=self.books.setdefault(r,{});f='bid' if t==1 else 'ask';b[f]=p;b[f+'_pending']=True;self.record('price',r)
 def tickSize(self,r,t,size):
  if t not in (0,3):return
  b=self.books.setdefault(r,{});f='bid' if t==0 else 'ask';b[f+'_size']=float(size)
  if f in b:b[f+'_pending']=False;b[f+'_received']=time.monotonic()
  self.record('l1',r)
 def tickGeneric(self,r,t,v):
  if t==49:self.books.setdefault(r,{})['halted']=v;self.record('halt',r)
 def tickByTickBidAsk(self,r,stamp,bid,ask,bs,ass,attrib):
  self.books[r]=dict(bid=bid,ask=ask,bid_size=float(bs),ask_size=float(ass));self.record('tbt',r,dict(server_second=stamp,bidPastLow=attrib.bidPastLow,askPastHigh=attrib.askPastHigh))

a=App();start=datetime.now(timezone.utc).isoformat();cpu=time.process_time();requests=[];cancellations=[];rounds=[];refreshes=[]
def cancel(r):
 kind=a.active.pop(r,None)
 if kind=='tbt':a.cancelTickByTickData(r)
 elif kind:a.cancelMktData(r)
 if kind:cancellations.append(r)
def request(r,c,kind):
 a.kinds[r]=kind;a.active[r]=kind;requests.append(dict(id=r,symbol=c.symbol,kind=kind,at=time.monotonic()))
 if kind=='tbt':a.reqTickByTickData(r,c,'BidAsk',0,False)
 else:a.reqMktData(r,c,'',False,False,[])
try:
 a.connect('172.17.0.1',7497,1500000000+random.randrange(10000000))
 thread=threading.Thread(target=a.run,daemon=True);thread.start()
 if not a.ready.wait(10):raise RuntimeError('NO_HANDSHAKE')
 groups=[['ALM','NTRA','TQQQ'],['CGEM','BIOA','TQQQ'],['TEM','ONDS','TQQQ']]
 serial=100;contracts={}
 for group_no,symbols in enumerate(groups):
  for symbol in symbols:
   if symbol in contracts:continue
   serial+=1;c=Contract();c.symbol=symbol;c.secType='STK';c.currency='USD';c.exchange='SMART';a.done[serial]=threading.Event();a.reqContractDetails(serial,c)
   if not a.done[serial].wait(8):raise RuntimeError('QUALIFICATION_TIMEOUT:'+symbol)
   cs={c.conId:c for c in a.details.get(serial,[]) if c.symbol==symbol and c.currency=='USD'}
   if len(cs)!=1:raise RuntimeError('QUALIFICATION_AMBIGUOUS:'+symbol)
   c=next(iter(cs.values()));c.exchange='SMART';contracts[symbol]=c
  a.reqMarketDataType(1);ids={};t0=time.monotonic()
  for symbol in symbols:
   serial+=1;l1=serial;request(l1,contracts[symbol],'resident');time.sleep(.08)
   serial+=1;tbt=serial;request(tbt,contracts[symbol],'tbt');ids[symbol]=dict(l1=l1,tbt=tbt);time.sleep(.15)
  rounds.append(dict(group=group_no,symbols=symbols,ids=ids,start=t0))
  print(json.dumps({'phase':'started','group':group_no,'symbols':symbols,'utc':datetime.now(timezone.utc).isoformat()}),flush=True)
  tested=set();next_status=30
  while time.monotonic()-t0<240:
   elapsed=time.monotonic()-t0
   serious=[e for e in a.errors if e['code'] in [100,101,420,10190,10197,1100,1101,1102,502,504]]
   if serious:raise RuntimeError('QUOTA_OR_CONNECTION_STOP:'+str(serious[-1]))
   if elapsed>20 and not any(x[2]=='tbt' and x[3] in [v['tbt'] for v in ids.values()] for x in a.events):raise RuntimeError('NO_TBT_COMPARISON_DATA')
   # Two short, staggered resubscription controls per symbol; never cancel baseline.
   for index,symbol in enumerate(symbols):
    for trial,base in enumerate([80,160]):
     key=(symbol,trial)
     if elapsed>=base+index*10 and key not in tested:
      tested.add(key);serial+=1;r=serial;old=dict(a.books.get(ids[symbol]['l1'],{}));t=time.monotonic();request(r,contracts[symbol],'refresh_control')
      refreshes.append(dict(symbol=symbol,group=group_no,id=r,resident_id=ids[symbol]['l1'],tbt_id=ids[symbol]['tbt'],start=t,before=old,end=t+8))
   for v in refreshes:
    if v['id'] in a.active and time.monotonic()>=v['end']:cancel(v['id'])
   if elapsed>=next_status:
    print(json.dumps({'phase':'progress','group':group_no,'elapsed':round(elapsed),'events':len(a.events),'errors':len(a.errors),'rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}),flush=True);next_status+=30
   time.sleep(.1)
  rounds[-1]['end']=time.monotonic()
  for r in list(a.active):cancel(r)
  time.sleep(1)
except Exception as exc:
 error=str(exc);print(json.dumps({'phase':'stopped','reason':error}),flush=True)
else:error=None
finally:
 for r in list(a.active):
  try:cancel(r)
  except Exception:pass
 a.disconnect()
 if 'thread' in locals():thread.join(timeout=3)
 result=dict(start=start,end=datetime.now(timezone.utc).isoformat(),error=error,rounds=rounds,refreshes=refreshes,requests=requests,cancellations=cancellations,types=a.types,errors=a.errors,events=a.events,dropped=a.dropped,cpu_seconds=time.process_time()-cpu,max_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,active_after_cleanup=a.active,reader_alive_after_cleanup=thread.is_alive() if 'thread' in locals() else False)
 with gzip.open('/out/raw.json.gz','wt',encoding='utf8') as f:json.dump(result,f,separators=(',',':'))
 print(json.dumps({'phase':'finished','error':error,'events':len(a.events),'requests':len(requests),'cancellations':len(cancellations),'cpu_seconds':result['cpu_seconds'],'rss_kib':result['max_rss_kib']}),flush=True)
