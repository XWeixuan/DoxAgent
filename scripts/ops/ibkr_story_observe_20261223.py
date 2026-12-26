"""Finite passive production resource/workflow sample; no commands to services."""
import json,sqlite3,subprocess,time
from pathlib import Path
from datetime import datetime,timezone

ROOT=Path('/var/lib/docker/volumes/doxagent-v2_v2-data/_data')
ROLES=['codex-worker','v2-scheduler','v2-message-collector','v2-content-enrichment','v2-message-bus','v2-maintenance','v2-initialization','v2-site-access']

def connection(rel):
    c=sqlite3.connect((ROOT/rel).as_uri()+'?mode=ro',uri=True,timeout=.2);c.row_factory=sqlite3.Row;return c

def sample_resources():
    out={}
    for role in ROLES:
        name='doxagent-v2-'+role+'-1'
        try:
            v=json.loads(subprocess.check_output(['docker','inspect',name]))[0]
            pid=v['State']['Pid'];path=Path('/sys/fs/cgroup')/Path('/proc',str(pid),'cgroup').read_text().split(':')[-1].strip().lstrip('/')
            out[role]=dict(id=v['Id'],started=v['State']['StartedAt'],memory=int((path/'memory.current').read_text()),cpu=dict(line.split() for line in (path/'cpu.stat').read_text().splitlines()),pressure=(path/'memory.pressure').read_text(),events=(path/'memory.events').read_text())
            out[role]['memory_peak']=int((path/'memory.peak').read_text())
        except Exception as e:out[role]={'unavailable':type(e).__name__}
    out['host']=dict(memory=Path('/proc/meminfo').read_text(),cpu_pressure=Path('/proc/pressure/cpu').read_text(),memory_pressure=Path('/proc/pressure/memory').read_text(),load=Path('/proc/loadavg').read_text())
    return out

def main():
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--seconds',type=int,default=300);args=p.parse_args()
    w=connection('workspaces/worker-jobs.sqlite3');b=connection('bus/bus.sqlite3')
    seq=w.execute('SELECT coalesce(max(sequence),0) FROM jobs').fetchone()[0]
    rowid=b.execute('SELECT coalesce(max(rowid),0) FROM live_articles').fetchone()[0]
    pending={};end=time.monotonic()+args.seconds
    while True:
        start=time.monotonic();out=dict(at=datetime.now(timezone.utc).isoformat(),resources=sample_resources())
        jobs=[dict(r) for r in w.execute("SELECT sequence,id,status,json_extract(payload,'$.created_at') created_at,json_extract(payload,'$.started_at') started_at,json_extract(payload,'$.finished_at') finished_at,json_extract(payload,'$.attempt_id') attempt_id,json_extract(payload,'$.error_code') error_code,json_extract(request,'$.task_phase') phase,json_extract(request,'$.node') node FROM jobs WHERE sequence>? ORDER BY sequence LIMIT 500",(seq,))]
        if jobs:seq=jobs[-1]['sequence']
        out['new_jobs']=jobs
        for job in jobs:
            info=w.execute("SELECT json_extract(request,'$.model'),json_extract(request,'$.ticker'),json_extract(payload,'$.run_id'),json_extract(payload,'$.resource_receipt.w3_case_phase') FROM jobs WHERE id=?",(job['id'],)).fetchone()
            job.update(model=info[0],ticker=info[1],run_id=info[2],receipt_phase=info[3])
        out['active_jobs']=[dict(r) for r in w.execute("SELECT id,status,json_extract(payload,'$.created_at') created_at,json_extract(payload,'$.started_at') started_at,json_extract(request,'$.task_phase') phase,json_extract(request,'$.node') node FROM jobs WHERE status IN ('queued','running') ORDER BY sequence LIMIT 200")]
        articles=[dict(r) for r in b.execute('SELECT rowid,article_key FROM live_articles WHERE rowid>? ORDER BY rowid LIMIT 500',(rowid,))]
        if articles:rowid=articles[-1]['rowid']
        for r in articles:pending[r['article_key']]=True
        if pending:
            out['articles']=[dict(r) for r in b.execute('SELECT article_key,source_id,state,first_seen_at,first_task_at,initial_task_at,initial_fetch_at,initial_request_at,initial_result_at,initial_outcome,acquired_at,outcome,attempt FROM live_articles WHERE article_key IN (SELECT value FROM json_each(?))',(json.dumps(list(pending)[:1000]),))]
            for r in out['articles']:
                if r['state'] in ('READY','NOT_APPLICABLE','MERGED'):pending.pop(r['article_key'],None)
        out['observer_work_ms']=round((time.monotonic()-start)*1000,2)
        print(json.dumps(out),flush=True)
        if time.monotonic()>=end:break
        time.sleep(min(10,max(0,end-time.monotonic())))

if __name__=='__main__':main()
