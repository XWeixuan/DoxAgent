"""Restore the previously accepted Native pair without changing application/prompt files."""
import copy
import importlib.util
import json
import subprocess
import time
from pathlib import Path

ROOT=Path('/var/lib/doxagent/releases')
spec=importlib.util.spec_from_file_location('owner',ROOT/'storage_release.py')
owner=importlib.util.module_from_spec(spec);spec.loader.exec_module(owner)
expected_cli='c4cb4712f6ea62a100be244148f2ed92add7306d649a236dcccbb3593d39ffbf'
expected_host='219eb1265524ec8161c6ee4880f8fb718c84d3234097dfa7b659ddd6f08d141e'
with owner.lock(ROOT):
 state=json.loads((ROOT/'state.json').read_text())
 config=json.loads((ROOT/'compose.current.json').read_text())
 directory=ROOT/'sweep235-w3-native-20261207';directory.mkdir(exist_ok=True)
 subprocess.run(['docker','tag','83d66c716e4c','doxagent-w3-native:verified-guidance-v2'],check=True)
 check='import pathlib,json,hashlib;from doxagent.codex_worker.w3_harness import require_native;r=pathlib.Path("/opt/doxagent/codex-runtime");require_native(r/"codex");assert hashlib.sha256((r/"codex").read_bytes()).hexdigest()=='+repr(expected_cli)+';assert hashlib.sha256((r/"codex-code-mode-host").read_bytes()).hexdigest()=='+repr(expected_host)+';print("VERIFIED_W3_NATIVE_V2")'
 manifest=dict(commit='d3800056da180ef1652357fbb41156d20202ca69',compose_command=state['compose_base_command'],components={})
 receipt=dict(donor='83d66c716e4c',cli_sha256=expected_cli,host_sha256=expected_host,roles={})
 for role in ['codex-worker','v2-scheduler']:
  current=state['components'][role]['current']['image']
  context=directory/role;context.mkdir(exist_ok=True)
  base='doxagent-w3-native:base-'+role
  subprocess.run(['docker','tag',current,base],check=True)
  import shlex
  recipe='FROM doxagent-w3-native:verified-guidance-v2 AS verified\nFROM '+base+'\nUSER root\nCOPY --from=verified /opt/doxagent/codex-runtime/ /opt/doxagent/codex-runtime/\nRUN chmod 0755 /opt/doxagent/codex-runtime/codex /opt/doxagent/codex-runtime/codex-code-mode-host\nRUN python -c '+shlex.quote(check)+'\n'
  (context/'Dockerfile').write_text(recipe)
  tag='doxagent-sweep235:native-v2-'+role
  owner.guarded_build(['docker','build','-t',tag,str(context)],cwd=context)
  image=owner.run(['docker','image','inspect','--format','{{.Id}}',tag])
  state.setdefault('owned_images',[]).append(image)
  state.setdefault('candidates',[]).append(dict(image=image,expires=time.time()+48*3600))
  candidate=copy.deepcopy(config['services'][role]);candidate['image']=image
  candidate['checks']=[['docker','exec','doxagent-v2-'+role+'-1','python','-c',check]]
  manifest['components'][role]=candidate
  receipt['roles'][role]=dict(before=current,after=image)
 owner.atomic(ROOT/'state.json',state)
 owner.atomic(directory/'manifest.private.json',manifest)
 owner.atomic(directory/'build.json',receipt)
 owner.reconcile=lambda *_:{'deferred':'host timer owns unrelated cleanup'}
 owner.deploy(ROOT,state,manifest)
 owner.atomic(directory/'deployed.json',receipt)
 print(json.dumps(receipt),flush=True)
