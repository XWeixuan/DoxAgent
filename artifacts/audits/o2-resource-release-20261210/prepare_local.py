"""Upload reviewed code and existing Owner, without exporting production secrets."""
import base64,hashlib,json,subprocess
from pathlib import Path
HERE=Path(__file__).resolve().parent;REPO=HERE.parents[2]
def call(args,**kwargs):return subprocess.check_output(args,text=True,**kwargs).strip()
commit=call(['git','rev-parse','HEAD'],cwd=REPO)
baseline=json.loads(Path('D:/DoxAgentBacktest/o2-resource-release-20261210/before.json').read_text())
worker=['capsule_child','capsules','job_store','jobs','process_tree','result_receipt','startup_admission','thread_lifecycle']
paths={'codex-worker':['src/doxagent/codex_worker/'+name+'.py' for name in worker]+['src/doxagent/resource_safety.py'],
       'v2-scheduler':['src/doxagent/persistent_runtime_v2/fast_execution.py','src/doxagent/persistent_runtime_v2/maintenance.py']}
roles={}
for role,names in paths.items():
    hashes={name:hashlib.sha256(subprocess.check_output(['git','show','4eb8ed11e:'+name],cwd=REPO).replace(b'\r\n',b'\n')).hexdigest() for name in names}
    roles[role]=dict(image=baseline['containers']['/doxagent-v2-'+role+'-1']['image'],baseline_hashes=hashes,
                    files={name:base64.b64encode((REPO/name).read_bytes()).decode() for name in names})
payload=dict(commit=commit,roles=roles,owner=base64.b64encode((REPO/'scripts/ops/storage_release.py').read_bytes()).decode())
encoded={n:base64.b64encode(b).decode() for n,b in {
    'release.py':(HERE/'release.py').read_bytes(),'smoke_linux.py':(HERE/'smoke_linux.py').read_bytes(),
    'payload.private.json':json.dumps(payload).encode()}.items()}
directory='/var/lib/doxagent/releases/o2-resource-'+commit[:12]
code='import base64,json,sys,os;from pathlib import Path;os.umask(0o077);p=Path('+repr(directory)+');p.mkdir(exist_ok=True);d=json.load(sys.stdin);[(p/n).write_bytes(base64.b64decode(v)) for n,v in d.items()];print(p)'
print(call(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=12','-o','ProxyCommand=none','doxagent-sg','sudo python3 -c '+__import__('shlex').quote(code)],input=json.dumps(encoded)))
(HERE/'release-root.txt').write_text(directory+'\n')
