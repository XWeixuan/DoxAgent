"""Finite read-only acceptance counters; never creates application repositories."""
import json,sqlite3
from pathlib import Path
from datetime import datetime,timezone,timedelta
ROOT=Path('/var/lib/docker/volumes/doxagent-v2_v2-data/_data')
def db(name):
 c=sqlite3.connect((ROOT/name).as_uri()+'?mode=ro',uri=True,timeout=.5);c.row_factory=sqlite3.Row
 c.execute('PRAGMA query_only=ON');return c
now=datetime.now(timezone.utc);w=db('workspaces/worker-jobs.sqlite3');a=db('bus/acquisition.sqlite3');b=db('bus/bus.sqlite3')
out=dict(at=now.isoformat(),job_sequence=w.execute('SELECT coalesce(max(sequence),0) FROM jobs').fetchone()[0])
out['public_stock']=[dict(r) for r in w.execute("SELECT coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary') inventory_group,state,count(*) n FROM w3_ready_slots WHERE case_id IS NULL AND state IN ('READY','BUILDING','RETIRING') GROUP BY 1,2")]
out['active_jobs']=[dict(r) for r in w.execute("SELECT id,status,json_extract(request,'$.node') node,json_extract(request,'$.task_phase') phase FROM jobs WHERE status IN ('queued','running')")]
out['collector_totals']=[dict(r) for r in a.execute("SELECT w.source_id,sum(h.requests) requests,sum(h.refreshes) refreshes,sum(h.failures) failures,sum(h.deferred) deferred,sum(h.latency_ms) latency_ms FROM collector_hour h JOIN collector_work w USING(work_id) WHERE h.hour>='2026-12-22T19' GROUP BY 1")]
out['capture_pending']=dict(a.execute('SELECT count(*) n,min(committed_at) oldest FROM capture_inbox').fetchone())
out['stream_cursors']={r[0]:b.execute('SELECT coalesce(max(stream_offset),0) FROM stream_items WHERE ticker=?',(r[0],)).fetchone()[0] for r in b.execute('SELECT ticker FROM ticker_monitoring_terms')}
out['wire_rows']=b.execute('SELECT count(*) FROM wire_story_inputs').fetchone()[0] if b.execute("SELECT 1 FROM sqlite_master WHERE name='wire_story_inputs'").fetchone() else None
print(json.dumps(out))
