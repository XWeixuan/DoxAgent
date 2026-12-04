import importlib.util,json,subprocess,time,sqlite3
from pathlib import Path
root=Path('/var/lib/doxagent/releases');directory=root/'w3-cache-41cc6d0d4598'
spec=importlib.util.spec_from_file_location('owner',directory/'owner.py');owner=importlib.util.module_from_spec(spec);spec.loader.exec_module(owner)
def inspect(name):return json.loads(subprocess.check_output(['docker','inspect',name]))[0]
with owner.lock(root):
 state=json.loads((root/'state.json').read_bytes());config=json.loads((root/'compose.current.json').read_bytes());manifest=json.loads((directory/'manifest.private.json').read_bytes())
 for role,baseline in manifest['baseline'].items():
  assert inspect('doxagent-v2-'+role+'-1')['Image']==baseline['image']
  assert config['services'][role]==baseline['config']
 original=inspect('doxagent-v2-v2-scheduler-1');policy=original['HostConfig']['RestartPolicy'];restart=policy['Name'] or 'no'
 if restart=='on-failure' and policy.get('MaximumRetryCount'):restart+=':'+str(policy['MaximumRetryCount'])
 recovery=dict(container=original['Id'],restart_policy=restart)
 owner.atomic(directory/'scheduler-drain.private.json',recovery)
 # Verify the running role supports the reviewed normal-exit/close path.
 subprocess.run(['docker','exec',original['Id'],'python','-c','from doxagent.runtime_scheduler.v2 import V2Scheduler;assert hasattr(V2Scheduler,"stop_if_idle");from doxagent.persistent_runtime_v2.service import PersistentRuntimeV2Service;assert callable(PersistentRuntimeV2Service.close)'],check=True)
 began=time.monotonic()
 try:
  subprocess.run(['docker','update','--restart=no',original['Id']],check=True)
  subprocess.run(['docker','kill','--signal=TERM',original['Id']],check=True)
  while inspect(original['Id'])['State']['Running']:
   if time.monotonic()-began>300:raise RuntimeError('graceful drain still running; no forced stop')
   time.sleep(1)
  assert inspect(original['Id'])['State']['ExitCode']==0,'Scheduler did not exit normally'
  drained=time.monotonic()-began
  print(json.dumps(dict(graceful_scheduler_exit=True,drain_seconds=drained)),flush=True)
  owner.reconcile=lambda *_:{'deferred':'normal host resource timer'}
  owner.deploy(root,state,manifest)
  receipt=dict(commit=manifest['commit'],roles={r:inspect('doxagent-v2-'+r+'-1')['Image'] for r in manifest['components']},at=time.time(),graceful_drain_seconds=drained)
  owner.atomic(directory/'deploy.json',receipt);print(json.dumps(receipt),flush=True)
 except BaseException:
  if subprocess.run(['docker','inspect',original['Id']],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:owner.resume_scheduler(recovery)
  raise
