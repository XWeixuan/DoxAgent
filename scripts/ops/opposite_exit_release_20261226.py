"""Publish reviewed opposite EXIT changes on the accepted role images."""

import hashlib
import json
import subprocess
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA = 'dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
BASELINE = Path('/var/lib/doxagent/releases/opposite-exit-20261226/baseline.private.json')
TRADE = ['src/doxagent/trade_execution/' + name + '.py' for name in (
    'executor', 'groups', 'intake', 'management', 'opposite_exit', 'repository', 'sessions')]
PROTOCOL = TRADE + [
    'src/doxagent/exit_strategy/repository.py',
    'src/doxagent/exit_strategy/schema.py',
    'src/doxagent/persistent_runtime_v2/trade_output.py',
    'src/doxagent/api_v2/wire_schema.json',
]
READ = [
    'src/doxagent/api_v2/wire_schema.json',
    'src/doxagent/v2_read/executions.py',
    'src/doxagent/v2_read/trade_outcomes.py',
    'src/doxagent/revenue_audit/projection.py',
]


def main():
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    baseline = json.loads(BASELINE.read_text())
    original = release.git
    release.git = lambda commit, path: (
        OWNER.read_bytes() if path == 'scripts/ops/storage_release.py' else original(commit, path)
    )
    # Activate the new producer last. Older intents lack the new signal metadata;
    # consumers/guards and the read contract are ready before any new signal.
    release.ROLES = ['v2-api', 'v2-projector', 'v2-web',
                     'v2-executor', 'v2-delivery', 'v2-scheduler']
    release.FILES_BY_ROLE = {
        'v2-api': READ + ['src/doxagent/revenue_audit/service.py',
                         'src/doxagent/revenue_audit/market.py',
                         'src/doxagent/trade_execution/sessions.py',
                         'src/doxagent/persistent_runtime_v2/calendar.py'],
        'v2-projector': READ,
        **{role: PROTOCOL for role in ('v2-executor', 'v2-delivery', 'v2-scheduler')},
    }
    release.COPY_ROOTS = ('src/doxagent',)

    def transform(role, path, candidate):
        # Every replaced file is checked against the captured running source.
        # Additions must still be absent; never overwrite a concurrent patch.
        raw = subprocess.check_output([
            'docker', 'exec', 'doxagent-v2-' + role + '-1', 'python', '-c',
            'from pathlib import Path; import sys; p=Path(' + repr('/app/' + path) +
            '); sys.stdout.buffer.write(p.read_bytes() if p.exists() else b"")'])
        assert hashlib.sha256(raw).hexdigest() == baseline[role]['hashes'][path], (role, path)
        return candidate

    release.SOURCE_TRANSFORM = transform
    import sys
    commit = sys.argv[sys.argv.index('--commit') + 1]
    release.ENV_BY_ROLE = {role: {'DOXAGENT_BUILD_COMMIT': commit}
                           for role in release.ROLES if role != 'v2-web'}
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA


if __name__ == '__main__':
    main()
