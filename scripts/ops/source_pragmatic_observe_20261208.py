"""Bounded read-only acceptance snapshot on the current lean collection plane."""
import json,sqlite3
from datetime import datetime,timezone
from pathlib import Path
from doxagent.message_bus_v2.collection_plane.observability import store_from_environment
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
IDS={'hims_related_press_releases','fly_commercial_newsrooms','eu_council_space','telecoms_satellite','via_satellite'}
def main():
    store=store_from_environment();repo=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False);heads=[];global_status={}
    for row in store.head_rows():
        if row.get('required',0)<=0 or row['unit'].startswith('TAIL:'):continue
        h=json.loads(row['head_json']);sid=row['binding_id'].split(':',1)[1];status=h.get('status');global_status[status]=global_status.get(status,0)+1
        if sid in IDS:heads.append({'source':sid,'binding':row['binding_id'],'unit':row['unit'],**{k:h.get(k)for k in ['status','last_attempt_at','last_success_at','last_error_code','last_error_message','last_latency_ms']}})
    with store.connect() as db:
        totals=[dict(r)for r in db.execute("SELECT w.source_id,SUM(h.seq) cycles,SUM(h.requests) requests,SUM(h.refreshes) refreshes,SUM(h.failures) failures,SUM(h.deferred) deferred FROM collector_hour h JOIN collector_work w ON h.work_id=w.work_id WHERE h.hour>='2026-12-08' GROUP BY w.source_id")]
        units=[dict(r)for r in db.execute("SELECT w.source_id,w.unit,SUM(h.seq) cycles,SUM(h.requests) requests,SUM(h.refreshes) refreshes,SUM(h.failures) failures,SUM(h.deferred) deferred FROM collector_hour h JOIN collector_work w ON h.work_id=w.work_id WHERE h.hour>='2026-12-08' AND w.source_id IN ('hims_related_press_releases','fly_commercial_newsrooms','eu_council_space','telecoms_satellite','via_satellite') GROUP BY w.source_id,w.unit")]
        work=[{'source':r['source_id'],'unit':r['unit'],'state':json.loads(r['state_json'])}for r in db.execute("SELECT source_id,unit,state_json FROM collector_work WHERE source_id IN ('hims_related_press_releases','fly_commercial_newsrooms')")]
        inbox=[dict(r)for r in db.execute('SELECT source_id,count(*) pending FROM capture_inbox GROUP BY source_id')]
    # Headline/URL and scalar checkpoint evidence only; no captured publisher text.
    for w in work:
        state=w.pop('state');w['endpoints']={url:{k:v for k,v in e.items() if k in ['baseline','last_success_at','last_error','error','retry_at','refresh_at','etag','last_modified']} for url,e in state.get('checkpoint',state).get('endpoints',{}).items()}
    with repo._connect() as db:
        claims=db.execute('SELECT COUNT(*) FROM live_articles WHERE claim_token IS NOT NULL').fetchone()[0]
    print(json.dumps({'at':datetime.now(timezone.utc).isoformat(),'sources':[{'source':sid,'version':repo.get_source(sid).version,'enabled':repo.get_source(sid).enabled,'bindings':[b.binding_id for b in repo.list_bindings(source_id=sid)]}for sid in sorted(IDS)],'heads':heads,'work':work,'totals':totals,'unit_totals':units,'inbox':inbox,'body_claims':claims,'global_status':global_status}))
if __name__=='__main__':main()
