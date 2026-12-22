"""Host-side read-only role/version and NWD-off proof. Never prints secrets."""
import datetime
import json
import subprocess

roles = {
    'bus': ('doxagent-v2-v2-message-bus-1', ['message_bus_v2/live.py','message_bus_v2/live_repository.py','message_bus_v2/storage_lane.py','message_bus_v2/collection_plane/bridge.py']),
    'collector': ('doxagent-v2-v2-message-collector-1', ['message_bus_v2/collection_plane/worker.py','message_bus_v2/collection_plane/config.py','message_bus_v2/press_streams.py','message_bus_v2/ibkr_news.py']),
    'scheduler': ('doxagent-v2-v2-scheduler-1', ['runtime_scheduler/v2.py','persistent_runtime_v2/w3.py','persistent_runtime_v2/fast_lane.py']),
    'worker': ('doxagent-v2-codex-worker-1', ['codex_worker/schema.py','codex_worker/sdk_runtime.py','codex_worker/thread_lifecycle.py','codex_worker/capsules.py']),
    'enrichment': ('doxagent-v2-v2-content-enrichment-1', ['content_enrichment/service.py','content_enrichment/pipeline.py']),
}
result = {'at': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'roles': {}}
for role, (name, files) in roles.items():
    info = json.loads(subprocess.check_output(['docker','inspect',name]))[0]
    env = dict(s.split('=',1) for s in info['Config']['Env'])
    code = 'from pathlib import Path; import hashlib,json; print(json.dumps({p:hashlib.sha256(Path("/app/src/doxagent/"+p).read_text().encode()).hexdigest() for p in '+repr(files)+'}))'
    hashes = json.loads(subprocess.check_output(['docker','exec',name,'python','-c',code]))
    result['roles'][role] = dict(image=info['Image'], started_at=info['State']['StartedAt'],
                                 nwd_installed=env.get('DOXAGENT_NWD_INSTALLED','false'), hashes=hashes)
for role, path, sql in [
    ('bus','/data/bus/bus.sqlite3',"SELECT count(*) FROM ticker_source_bindings WHERE ticker='NWD'"),
    ('scheduler','/data/runtime/runtime.sqlite3',"SELECT count(*) FROM runtime_values WHERE namespace='nwd_control'")]:
    code = 'import sqlite3,json; db=sqlite3.connect("file:'+path+'?mode=ro",uri=True,timeout=1); print(json.dumps(db.execute('+repr(sql)+').fetchone()[0]))'
    result[role + '_nwd_rows'] = json.loads(subprocess.check_output(['docker','exec',roles[role][0],'python','-c',code]))
result['stats'] = subprocess.check_output(['docker','stats','--no-stream','--format','{{.Name}} {{.CPUPerc}} {{.MemUsage}}'],text=True).splitlines()
print(json.dumps(result,ensure_ascii=True,indent=2))
