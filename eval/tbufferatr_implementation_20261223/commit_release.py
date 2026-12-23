"""Create a task-only commit without touching the user's index or worktree HEAD."""
import os,subprocess,tempfile
from pathlib import Path
R=Path(__file__).resolve().parents[2]
def git(*args,**kw):return subprocess.check_output(['git',*args],cwd=R,**kw).decode().strip()
files=['src/doxagent/trade_execution/planning.py','src/doxagent/trade_execution/repository.py',
       'src/doxagent/trade_execution/configuration.py','tests/fixtures/dynamic-exit-l1.json',
       'src/doxagent/trade_execution/ibkr_session.py','src/doxagent/trade_execution/strategy.py',
       'src/doxagent/api_v2/wire_schema.json','dev_plan/workflow_v2/api_contract/doxagent-v2-api.types.ts',
       'frontend/v2/src/core/wire-schema.json','frontend/v2/src/pages/overview/trading-config.tsx',
       'frontend/v2/tests/browser/trading-config.spec.ts','tests/test_dynamic_exit.py',
       'scripts/ops/tbufferatr_release_20261223.py']
files += ['src/doxagent/exit_strategy/'+n for n in ['schema.py','dynamic.py','market.py','repository.py','runner.py']]
entry='\n2026-12-23 TbufferATR V2: versioned dynamic profit/loss protection with expiring loss evidence; preserve/revalue evidence across fills and fees, latch confirmed exits across CAS retries. Reuse existing executor, 5% observation spread and unchanged LMT tolerance. Add exit-strategy selector with legacy compatibility. Targeted 71-entry paired replay, actual L1 BIOA/CGEM, isolated production-host 3-position SQLite workload and browser validation; reverse-intent logic remains owned by its separate branch.\n'
with tempfile.TemporaryDirectory(dir='D:/DoxAgentResearch')as tmp:
 env=dict(os.environ,GIT_INDEX_FILE=str(Path(tmp)/'index'))
 git('read-tree','HEAD',env=env)
 for f in files:
  blob=git('hash-object','-w','--',f);git('update-index','--add','--cacheinfo','100644',blob,f,env=env)
 content=git('show','HEAD:changelog')+entry
 blob=git('hash-object','-w','--stdin',input=content.encode());git('update-index','--add','--cacheinfo','100644',blob,'changelog',env=env)
 tree=git('write-tree',env=env);commit=git('commit-tree',tree,'-p','HEAD',input=b'Implement versioned TbufferATR V2 exits and strategy selector\n')
 branch='codex/tbufferatr-v2-complete-20261223';git('update-ref','refs/heads/'+branch,commit)
 (R/'eval/tbufferatr_implementation_20261223/release-commit.txt').write_text(commit+'\n'+branch)
 print(commit,branch)
