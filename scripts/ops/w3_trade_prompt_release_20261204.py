"""Publish trade-only prompts on the current Scheduler/Worker, preserving other releases."""
import hashlib
import json
import subprocess
import sys

import dynamic_ownership_release as release
import runtime_transaction_release_20261202 as flow

BASE = '484195425'
SCHEDULER = ['persistent_runtime_v2/'+name+'.py' for name in (
    'w3_assets','execution_bundle','factory','service','w3','w3_execution','selection')]
REPLAY = ['w3_backtest/'+name+'.py' for name in (
    'runner','cli','decision_runner','curated','live_evaluation','live_launcher')]
ROLE_FILES = {
    'codex-worker': ['src/doxagent/codex_worker/sdk_runtime.py'],
    'v2-scheduler': ['src/doxagent/'+p for p in SCHEDULER+REPLAY] +
                    ['prompts/persistent_runtime_v2/w3/'+p for p in ('trade.md','operations.md','weekend_sweep.md')],
}
release.FILES_BY_ROLE = ROLE_FILES
release.ROLES = list(ROLE_FILES)
flow.ROLE_FILES = ROLE_FILES

if __name__ == '__main__':
    if sys.argv[1] == 'build':
        for role,paths in ROLE_FILES.items():
            for path in paths:
                if not path.startswith('src/'):
                    continue
                expected=release.git(BASE,path)
                actual=flow.actual('doxagent-v2-'+role+'-1',path)
                if hashlib.sha256(expected).digest()!=hashlib.sha256(actual).digest():
                    raise RuntimeError('Review existing component drift before replacing '+role+' '+path)
        code="from pathlib import Path;from doxagent.settings import DoxAgentSettings;assert Path(DoxAgentSettings().persistent_runtime_v2_w3_prompt_root).resolve()==Path('/app/prompts/persistent_runtime_v2/w3')"
        subprocess.run(['docker','exec','doxagent-v2-v2-scheduler-1','python','-c',code],check=True)
    if sys.argv[1] == 'finish':
        flow.main()
    else:
        release.main()
