"""Execute isolated tests on the existing host; no production files or services change."""
import base64,json,subprocess,sys
from pathlib import Path
R=Path(__file__).resolve().parent;repo=R.parent.parent
sources={'.'.join(p.relative_to(repo/'src').with_suffix('').parts):p.read_text(encoding='utf-8')for p in (repo/'src/doxagent/exit_strategy').glob('*.py')if p.name!='__init__.py'}
if '--deployed' in sys.argv:
 sources={}
names=['test_dynamic_exit.py','test_exit_strategy.py','test_trade_groups_capital.py','test_execution_configuration.py','test_execution_critical_path.py','test_v3_admission_recovery.py','test_trade_execution.py','test_trade_execution_shared_equity.py']
files={'tests/'+n:(repo/'tests'/n).read_text(encoding='utf-8')for n in names}
fixture='eval/trade_execution/20260928_audit/ledger_redacted.json';files[fixture]=(repo/fixture).read_text(encoding='utf-8');files['tests/__init__.py']=''
payload=base64.b64encode(json.dumps(dict(sources=sources,files={},harness=(R/'server_harness.py').read_text(encoding='utf-8'))).encode()).decode()
remote="""import base64,json,sys,tempfile,os,importlib.abc,importlib.util
from pathlib import Path
data=json.loads(base64.b64decode(PAYLOAD))
class Overlay(importlib.abc.MetaPathFinder,importlib.abc.Loader):
 def find_spec(self,name,path=None,target=None):
  return importlib.util.spec_from_loader(name,self)if name in data['sources']else None
 def create_module(self,spec):return None
 def exec_module(self,module):
  module.__file__='/isolated-overlay/'+module.__name__.replace('.','/')+'.py'
  exec(compile(data['sources'][module.__name__],module.__file__,'exec'),module.__dict__)
with tempfile.TemporaryDirectory(prefix='dox-exit-validation-')as temp:
 for n,s in data['files'].items():
  p=Path(temp)/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(s)
 sys.path.insert(0,temp);sys.meta_path.insert(0,Overlay());os.chdir(temp)
 exec(compile(data['harness'],'isolated-workload','exec'))
""".replace('PAYLOAD',repr(payload))
enc=base64.b64encode(remote.encode()).decode();cmd='sudo -n docker exec -i doxagent-v2-v2-executor-1 python -u -c "import base64;exec(base64.b64decode(\''+enc+'\'))"'
# Pipe payload through stdin rather than exceed platform command-line size.
loader='import sys,base64;exec(base64.b64decode(sys.stdin.read()))'
small=base64.b64encode(loader.encode()).decode();cmd='sudo -n docker exec -i doxagent-v2-v2-executor-1 python -u -c "import base64;exec(base64.b64decode(\''+small+'\'))"'
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=10','-o','ProxyCommand=none','doxagent-sg',cmd],input=enc,text=True,capture_output=True,timeout=180)
(R/('server-validation-deployed.log'if '--deployed'in sys.argv else'server-validation.log')).write_text(r.stdout+'\n'+r.stderr,encoding='utf-8');print(r.returncode,r.stdout[-3000:],r.stderr[-1000:])
