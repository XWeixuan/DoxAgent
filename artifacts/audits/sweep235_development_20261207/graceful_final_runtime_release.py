import importlib.util,json,pathlib,subprocess,time,sqlite3
root=pathlib.Path('/var/lib/doxagent/releases');spec=importlib.util.spec_from_file_location('owner',root/'storage_release.py');o=importlib.util.module_from_spec(spec);spec.loader.exec_module(o)
with o.lock(root):
 state=json.loads((root/'state.json').read_text());directory=root/'runtime-clock-47ca6c7df7fb';manifest=json.loads((directory/'manifest.private.json').read_text())
 info=json.loads(o.run(['docker','inspect','doxagent-v2-v2-scheduler-1']))[0]
 assert info['Image']==manifest['baseline'],'review actual baseline'
 restart=info['HostConfig']['RestartPolicy']['Name'];receipt=dict(container=info['Id'],restart_policy=restart,protocol='existing SIGTERM + Runtime.close drain',requested_at=time.time())
 o.atomic(directory/'graceful-drain.json',receipt)
 subprocess.run(['docker','update','--restart=no',info['Id']],check=True,stdout=subprocess.DEVNULL)
 try:
  subprocess.run(['docker','kill','--signal=TERM',info['Id']],check=True,stdout=subprocess.DEVNULL)
  deadline=time.monotonic()+180
  while time.monotonic()<deadline:
   current=json.loads(o.run(['docker','inspect','doxagent-v2-v2-scheduler-1']))[0]
   assert current['Id']==info['Id'],'role changed during drain'
   if not current['State']['Running']:break
   time.sleep(1)
  else:raise TimeoutError('normal drain still active; no forced kill')
  receipt['drained_at']=time.time();o.atomic(directory/'graceful-drain.json',receipt)
  o.reconcile=lambda *_:{'deferred':'existing owner timer handles cleanup'}
  result=o.deploy(root,state,manifest);o.atomic(directory/'deployed.json',dict(at=time.time(),result=result,drain=receipt));print(json.dumps(dict(result=result,drain=receipt)),flush=True)
 except BaseException:
  current=json.loads(o.run(['docker','inspect','doxagent-v2-v2-scheduler-1']))[0]
  if current['Id']==info['Id']:o.resume_scheduler(receipt)
  raise
