"""Bounded read-only current heads/hour counters, no legacy cycle ledger."""
import collections
from datetime import datetime, timezone
import json
import re

from doxagent.message_bus_v2.collection_plane.observability import store_from_environment


def main():
    store=store_from_environment();heads=[];summary=collections.defaultdict(collections.Counter)
    for row in store.head_rows():
        if row.get('required',0)<=0 or row['unit'].startswith('TAIL:'):continue
        h=json.loads(row['head_json']);sid=row['binding_id'].split(':',1)[1]
        summary[sid][h.get('status')]+=1
        h['last_error_message']=re.sub(r'(?i)([?&](?:token|api_key|apikey)=)[^&\s\x27\x22]+',r'\1[REDACTED]',h.get('last_error_message')or'') or None
        heads.append({'binding':row['binding_id'],'source':sid,'unit':row['unit'],
            **{k:h.get(k)for k in ['status','last_attempt_at','last_success_at','last_error_code',
                 'last_error_message','last_latency_ms','http_timing','ir_endpoint','coverage_plan',
                 'barrons_observation','rss_fallback_available']}})
    with store.connect() as db:
        totals=[dict(r)for r in db.execute("""SELECT w.source_id,SUM(h.seq) cycles,
          SUM(h.requests) requests,SUM(h.refreshes) refreshes,SUM(h.failures) failures,
          SUM(h.deferred) deferred FROM collector_hour h JOIN collector_work w ON h.work_id=w.work_id
          WHERE h.hour >= '2026-12-08' GROUP BY w.source_id""")]
    print(json.dumps({'at':datetime.now(timezone.utc).isoformat(),'summary':summary,'heads':heads,'totals':totals}))


if __name__=='__main__':main()
