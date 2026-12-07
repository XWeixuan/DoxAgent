"""Bounded read-only acquisition snapshot; use counter deltas, not historic reds."""
import json
from datetime import datetime, timezone
from doxagent.message_bus_v2.collection_plane.observability import store_from_environment

SOURCES={'barrons_ticker_news','technews_hardware','via_satellite','ionq_nautilus_rss',
         'fcc_space_filings','ctee_semiconductor','nist_news','google_news_search_rss',
         'wisekey_press_releases','spglobal_metals_mining','eu_council_space','telecoms_satellite'}

def main():
    store=store_from_environment(); heads=[]
    for row in store.head_rows():
        if row.get('required',0)<=0:
            continue
        sid=row['binding_id'].split(':',1)[1]
        if sid not in SOURCES:
            continue
        h=row.get('head_json') or {}
        if isinstance(h,str): h=json.loads(h)
        heads.append({'binding':row['binding_id'],'unit':row['unit'],
            **{key:h.get(key) for key in ['status','last_attempt_at','last_success_at','last_capture_at',
                 'last_error_code','last_error_message','last_latency_ms','barrons_observation','http_timing','coverage_plan',
                 'rss_fallback_available','window_coverage']}})
    with store.connect() as db:
        totals=[dict(row) for row in db.execute('''
          SELECT w.source_id,SUM(h.seq) cycles,SUM(h.requests) requests,SUM(h.refreshes) refreshes,
            SUM(h.failures) failures,SUM(h.deferred) deferred,SUM(h.latency_ms) latency_ms
          FROM collector_hour h JOIN collector_work w ON h.work_id=w.work_id
          WHERE h.hour >= '2026-12-07' GROUP BY w.source_id
        ''') if row['source_id'] in SOURCES]
    print(json.dumps({'at':datetime.now(timezone.utc).isoformat(),'heads':heads,'totals':totals}))

if __name__=='__main__':main()
