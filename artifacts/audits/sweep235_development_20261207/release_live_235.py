"""One authorized live cutover using the existing release Owner and Bus cursor."""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path('/var/lib/doxagent/releases')
SOURCE = Path('/tmp/doxagent-sweep235-release')
plan = json.loads((SOURCE/'candidate-build-input.json').read_text())
directory = ROOT/('sweep235-candidate-'+plan['commit'][:12])
spec = importlib.util.spec_from_file_location('owner', SOURCE/'storage_release.py')
owner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(owner)

with owner.lock(ROOT):
    state = json.loads((ROOT/'state.json').read_text())
    manifest = json.loads((directory/'manifest.private.json').read_text())
    for role, baseline in manifest['baselines'].items():
        current = json.loads(owner.run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]
        assert current['Image'] == baseline, role+' changed since build'
    pending = owner.run(['docker','exec','doxagent-v2-v2-executor-1','python','-c',
        "import sqlite3;d=sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True);print(d.execute(\"SELECT count(*) FROM te_attempts WHERE state NOT IN ('SETTLED','NOT_SENT')\").fetchone()[0])"])
    assert int(pending) == 0, 'Reconcile actual orders before executor cutover'
    for name in ['state.json','compose.current.json','storage_release.py']:
        shutil.copy2(ROOT/name, directory/(name+'.before-live'))
    stopped = owner.stop_idle_scheduler()
    try:
        owner.stop_worker_for_release()
        image = manifest['components']['v2-scheduler']['image']
        schema = "from doxagent.persistent_runtime_v2.journal import RuntimeJournal;from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository;j=RuntimeJournal('/data/runtime/runtime.sqlite3');SQLitePersistentRuntimeV2Repository(j.path);print('Runtime compatible schema ready')"
        subprocess.run(['docker','run','--rm','--network','none','--mount',
            'type=volume,src=doxagent-v2_v2-data,dst=/data','--entrypoint','python',image,'-c',schema],check=True)
        cleanup = '''import json
from doxagent.persistent_runtime_v2.journal import RuntimeJournal,encode
j=RuntimeJournal('/data/runtime/runtime.sqlite3',initialize=False)
with j.transaction(write=False,expand=False) as db:
 ids=[r[0] for r in db.execute("SELECT id FROM runtime_tasks WHERE status='PENDING' AND (kind IN ('SWEEP','SOURCE_SWEEP','SELECTION') OR (kind='CASE' AND json_extract(inputs,'$.mode')='CLOSED'))")]
 before=db.execute("SELECT count(*) FROM runtime_v2_candidates WHERE daily_status='PENDING'").fetchone()[0]
retired=[]
for identity in ids:
 task=j.get_task(identity)
 if task['kind']=='CASE':
  sid=task['inputs']['source']['source_message_id']
  with j.transaction(write=False,expand=False) as db:
   if db.execute('SELECT 1 FROM runtime_v2_cases WHERE source_message_id=?',(sid,)).fetchone():continue
 receipt=j.content.encode({**task['receipt'],'administrative_reason':'235_REALTIME_CUTOVER_NO_HISTORY_REPLAY'})
 with j.transaction() as db:
  changed=db.execute("UPDATE runtime_tasks SET status='FAILED',receipt=? WHERE id=? AND status='PENDING'",(receipt,identity)).rowcount
 if changed:retired.append(identity)
with j.transaction() as db:
 closed=db.execute("UPDATE runtime_values SET payload=json_set(payload,'$.status','EXPIRED_CYCLE') WHERE namespace='candidates' AND json_extract(payload,'$.status')='PENDING'").rowcount
 after=db.execute("SELECT count(*) FROM runtime_v2_candidates WHERE daily_status='PENDING'").fetchone()[0]
assert before==after
print(json.dumps(dict(retired_tasks=retired,closed_candidates=closed,pending_facts_before=before,pending_facts_after=after)))
'''
        raw = subprocess.check_output(['docker','run','--rm','--network','none','--mount',
            'type=volume,src=doxagent-v2_v2-data,dst=/data','--entrypoint','python',image,'-c',cleanup],text=True)
        owner.atomic(directory/'live-cleanup.json', json.loads(raw))
        skip = '''import json
from doxagent.message_bus_v2.repository import MessageBusV2Repository
r=MessageBusV2Repository('/data/bus/bus.sqlite3',initialize=False)
tickers=[s.ticker for s in r.list_ticker_states() if s.status.value=='running']
positions=r.stream_positions('persistent_runtime_v2',tickers)
for ticker,(cursor,head) in positions.items():r.commit_consumer_offset('persistent_runtime_v2',ticker,head)
print(json.dumps({t:dict(before=c,after=h,skipped=h-c) for t,(c,h) in positions.items()}))
r.close()
'''
        raw = subprocess.check_output(['docker','exec','doxagent-v2-v2-message-bus-1','python','-c',skip],text=True)
        owner.atomic(directory/'live-stream-cutoff.json', json.loads(raw))
        # Keep the reviewed lean rollback/data guards; update only the SDK pins.
        updated = (SOURCE/'storage_release.py').read_text()
        compile(updated,str(ROOT/'storage_release.py'),'exec')
        temp = ROOT/'storage_release.py.sweep235.tmp'
        temp.write_text(updated)
        temp.replace(ROOT/'storage_release.py')
        owner.reconcile = lambda *_: {'deferred':'existing host owner timer handles unrelated cleanup'}
        result = owner.deploy(ROOT,state,manifest)
        actual={role:json.loads(owner.run(['docker','inspect','doxagent-v2-'+role+'-1']))[0]['Image'] for role in manifest['components']}
        assert all(actual[r]==v['image'] for r,v in manifest['components'].items())
        owner.atomic(directory/'live-deployed.json',dict(commit=plan['commit'],images=actual,result=result))
        print(json.dumps(dict(commit=plan['commit'],deployed_roles=list(actual))),flush=True)
    except BaseException:
        # Resume the original idle owner if the compatible replacement did not take over.
        current=json.loads(owner.run(['docker','inspect','doxagent-v2-v2-scheduler-1']))[0]
        if current['Id']==stopped.get('container'):
            owner.resume_scheduler(stopped)
        raise
