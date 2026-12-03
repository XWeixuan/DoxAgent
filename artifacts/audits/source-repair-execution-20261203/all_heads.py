"""Read-only required-unit snapshot, not a historical success-rate audit."""
import json,sqlite3,collections,datetime
c=sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro',uri=True);c.execute('pragma query_only=on')
out={}
for sid,ticker,unit,raw in c.execute('select source_id,ticker,unit,head_json from units where required=1'):
 h=json.loads(raw);x=out.setdefault(sid,{'statuses':collections.Counter(),'not_succeeded':[]});x['statuses'][h.get('status')]+=1
 if h.get('status')!='succeeded': x['not_succeeded'].append({'ticker':ticker,'unit':unit,**{k:h.get(k) for k in ['status','last_success_at','last_attempt_at','last_error_code']}})
print(json.dumps({'at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'sources':out}))
