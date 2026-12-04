"""One bounded, read-only production snapshot; run as host root, no model calls."""
import argparse
import hashlib
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import zipfile


def db(path):
    conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.2)
    conn.row_factory = sqlite3.Row
    return conn


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--after', type=int, default=0)
    args = parser.parse_args()
    info = json.loads(subprocess.check_output(['docker', 'inspect', 'doxagent-v2-codex-worker-1']))[0]
    data = Path(next(m['Source'] for m in info['Mounts'] if m['Destination'] == '/data'))
    workspaces = data / 'workspaces'
    worker = db(workspaces / 'worker-jobs.sqlite3')
    runtime = db(data / 'runtime/runtime.sqlite3')
    native_path = data / 'codex-home/state_5.sqlite'
    native = db(native_path) if native_path.exists() else None
    result = dict(at=datetime.now(timezone.utc).isoformat(), after=args.after,
                  max_sequence=worker.execute('SELECT max(sequence) FROM jobs').fetchone()[0])
    result['active_jobs'] = [dict(r) for r in worker.execute(
        "SELECT id,status FROM jobs WHERE status IN ('queued','running') LIMIT 20")]
    result['stock'] = [dict(r) for r in worker.execute(
        "SELECT state,case_id IS NULL unclaimed,count(*) n FROM w3_ready_slots "
        "WHERE state IN ('READY','BUILDING','BOUND','RETIRING') GROUP BY state,unclaimed")]
    result['ready'] = [dict(r) for r in worker.execute(
        "SELECT id,state,thread_id,case_id,json_extract(config,'$.profile.model') model,"
        "json_extract(config,'$.parent_thread_id') parent,json_extract(config,'$.w3_harness_profile') harness FROM w3_ready_slots "
        "WHERE state IN ('READY','BUILDING') ORDER BY created_at DESC LIMIT 20")]
    health_code = '''import json,os,urllib.request
q=urllib.request.Request('http://127.0.0.1:8791/v1/w3/readiness',headers={'Authorization':'Bearer '+os.environ['DOXAGENT_CODEX_WORKER_BEARER_TOKEN']})
v=json.load(urllib.request.urlopen(q,timeout=4));print(json.dumps({k:v[k] for k in ('ready','profiles','dispatcher','retirement')}))'''
    read = subprocess.run(['docker', 'exec', info['Id'], 'python', '-c', health_code], capture_output=True, text=True)
    result['readiness'] = json.loads(read.stdout) if read.returncode == 0 else dict(unavailable=True)
    rows = worker.execute(
        "SELECT sequence,id,status,json_extract(payload,'$.run_id') run_id,"
        "json_extract(payload,'$.attempt_id') attempt_id,json_extract(payload,'$.thread_id') thread_id,"
        "json_extract(payload,'$.turn_id') turn_id,json_extract(payload,'$.created_at') created_at,"
        "json_extract(payload,'$.started_at') started_at,json_extract(payload,'$.finished_at') finished_at,"
        "json_extract(payload,'$.error_code') error_code,json_extract(payload,'$.error_message') error_message,"
        "json_extract(payload,'$.resource_receipt.w3_case_phase') phase,"
        "json_extract(payload,'$.resource_receipt.capsule_startup_timing.sdk_start.milestones') parameters,"
        "json_extract(payload,'$.resource_receipt.capsule_startup_timing.sdk_start.elapsed_ms') sdk_start_ms,"
        "json_extract(payload,'$.telemetry') telemetry,"
        "json_extract(request,'$.task_phase') request_phase,json_extract(request,'$.model') model,"
        "json_extract(request,'$.service_tier') tier,json_extract(request,'$.w3_harness_profile') harness, "
        "json_extract(request,'$.output_schema') format FROM jobs WHERE sequence>? "
        "AND (json_extract(payload,'$.resource_receipt.w3_case_phase') IS NOT NULL "
        "OR json_extract(request,'$.task_phase') IS NOT NULL) ORDER BY sequence LIMIT 500", (args.after,)).fetchall()
    result['jobs'] = []
    for row in rows:
        value = dict(row)
        value.pop("error_message", None)
        fmt=value.pop("format", None)
        value["schema_hash"] = hashlib.sha256(json.dumps(json.loads(fmt),sort_keys=True).encode()).hexdigest() if fmt else None
        milestone = json.loads(value.pop('parameters') or '{}').get('sdk.turn_parameters', {})
        value['model'] = milestone.get('model') or value['model']
        value['tier'] = milestone.get('turn_service_tier') or value['tier']
        value['effort'] = milestone.get('effort')
        value['phase'] = value['phase'] or value.pop('request_phase')
        if not value.get('harness'):
            frozen = worker.execute("SELECT json_extract(config,'$.w3_harness_profile') FROM w3_ready_slots WHERE run_id=? LIMIT 1", (value['run_id'],)).fetchone()
            if frozen and frozen[0]:
                value['harness']=frozen[0]
                value['harness_source']='ready_slot'
        else:
            value['harness_source']='request'
        value['telemetry'] = json.loads(value['telemetry']) if value['telemetry'] else None
        if value['telemetry']:
            value['telemetry'] = {k:v for k,v in value['telemetry'].items()
                                  if k in ('usage','observed_usage','usage_source','usage_complete',
                                           'sdk_duration_ms','worker_wall_time_ms','failures')}
        invocation = runtime.execute("SELECT payload FROM runtime_values WHERE namespace='worker_invocations' AND key=?",
                                     (value['id'],)).fetchone()
        if invocation:
            meta = json.loads(invocation[0])
            value.update({k:meta.get(k) for k in ('case_id','ticker','provider_outcome')})
            value['model'] = value['model'] or meta.get('model')
        if not value.get('case_id'):
            slot = worker.execute('SELECT case_id FROM w3_ready_slots WHERE run_id=? LIMIT 1',
                                  (value['run_id'],)).fetchone()
            if slot:
                value['case_id'] = slot[0]
        if value.get('case_id'):
            case = runtime.execute('SELECT ticker,status,technical_status FROM runtime_v2_cases WHERE case_id=?',
                                   (value['case_id'],)).fetchone()
            value['case'] = dict(case) if case else None
            value['stages'] = [dict(r) for r in runtime.execute(
                'SELECT phase,status,thread_id,attempt,worker_job_id,disposition,error FROM runtime_v2_w3_stages WHERE case_id=?',
                (value['case_id'],))]
        if native and value['thread_id']:
            path = native.execute('SELECT rollout_path FROM threads WHERE id=?', (value['thread_id'],)).fetchone()
            stored = Path(path[0]) if path and path[0] else None
            if stored and stored.is_relative_to('/data'):
                stored = data / stored.relative_to('/data')
            if stored and stored.is_relative_to(data) and stored.is_file():
                try:
                    with stored.open() as stream:
                        meta = json.loads(stream.readline(512*1024))['payload']
                    value['native_identity'] = {k:meta.get(k) for k in
                        ('id','session_id','cache_affinity_session_id','forked_from_id','history_mode')}
                except (OSError, ValueError, KeyError):
                    pass
        if all(isinstance(value[k], str) and re.fullmatch(r'[A-Za-z0-9_-]+', value[k])
               for k in ('run_id','attempt_id')):
            relative = 'attempts/' + value['attempt_id'] + '/audit/'
            folder = workspaces / value['run_id'] / relative
            usage = folder / 'response_usage.json'
            if usage.is_file():
                value['response_usage'] = json.loads(usage.read_text())
                value['summary_file'] = (folder / 'reasoning_summary.jsonl').is_file()
                value['audit_source'] = 'workspace'
            else:
                archive = workspaces / '.w3-case-archives' / (value['run_id'] + '.zip')
                if archive.is_file():
                    try:
                        with zipfile.ZipFile(archive) as saved:
                            value['response_usage'] = json.loads(saved.read(relative + 'response_usage.json'))
                            value['summary_file'] = relative + 'reasoning_summary.jsonl' in saved.namelist()
                        value['audit_source'] = 'existing_case_archive'
                    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
                        pass
            if not value.get('schema_hash'):
                shape=folder.parent / 'output_schema.json'
                body=shape.read_bytes() if shape.is_file() else None
                if body is None:
                    saved_path=workspaces / '.w3-case-archives' / (value['run_id'] + '.zip')
                    if saved_path.is_file():
                        try:
                            with zipfile.ZipFile(saved_path) as saved:
                                body=saved.read('attempts/'+value['attempt_id']+'/output_schema.json')
                        except (OSError,KeyError,zipfile.BadZipFile):
                            pass
                if body:
                    value['schema_hash']=hashlib.sha256(json.dumps(json.loads(body),sort_keys=True).encode()).hexdigest()
            diagnostic = folder / 'cache_attribution.jsonl' 
            if diagnostic.is_file():
                raw=diagnostic.read_bytes()[:65538]
            else:
                archive = workspaces / '.w3-case-archives' / (value['run_id'] + '.zip')
                raw=b''
                if archive.is_file():
                    try:
                        with zipfile.ZipFile(archive) as saved:
                            with saved.open(relative + 'cache_attribution.jsonl') as stream:
                                raw=stream.read(65538)
                    except (OSError,KeyError,zipfile.BadZipFile):
                        pass
            if raw:
                try:
                    value['cache_attribution']=[json.loads(line) for line in raw.splitlines()[:2]]
                except ValueError:
                    value['cache_attribution_unavailable']=True
        result['jobs'].append(value)
    result['roles'] = {}
    for role in ('codex-worker','v2-scheduler'):
        i=json.loads(subprocess.check_output(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
        result['roles'][role]=dict(image=i['Image'],running=i['State']['Running'],health=i['State'].get('Health',{}).get('Status'),restarts=i['RestartCount'],oom=i['State'].get('OOMKilled'),started=i['State']['StartedAt'])
    result['job_limit_reached'] = len(rows) == 500
    stats = subprocess.run(['docker','stats','--no-stream','--format','{{json .}}',
                            'doxagent-v2-codex-worker-1','doxagent-v2-v2-scheduler-1'],
                           capture_output=True, text=True)
    result['stats'] = [json.loads(line) for line in stats.stdout.splitlines()] if stats.returncode == 0 else []
    for conn in (worker,runtime,native):
        if conn:
            conn.close()
    print(json.dumps(result, separators=(',', ':')))


if __name__ == '__main__':
    main()
