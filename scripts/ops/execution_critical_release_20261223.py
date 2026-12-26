"""Release the reviewed executor/delivery protocol through the installed owner."""
import hashlib
import sys
from pathlib import Path

import dynamic_ownership_release as release


OWNER = Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA = 'dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'


def main():
    # Pin the actual production owner; this component change never upgrades it.
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda commit, path: (
        OWNER.read_bytes() if path == 'scripts/ops/storage_release.py' else original(commit, path)
    )
    commit = sys.argv[sys.argv.index('--commit') + 1]
    files = release.run(['sudo', '-u', 'ubuntu', 'git', '-C', str(release.REPO),
                         'ls-tree', '-r', '--name-only', commit, '--',
                         'src/doxagent/trade_execution', 'src/doxagent/exit_strategy']).splitlines()
    files += ['src/doxagent/persistent_runtime_v2/journal.py',
              'src/doxagent/persistent_runtime_v2/trade_output.py', 'src/doxagent/w3_timing.py']
    # The package copies make all protocol participants use the same helpers;
    # each image otherwise retains its own current dependencies and settings.
    release.ROLES = ['v2-scheduler', 'v2-delivery', 'v2-executor']
    release.FILES_BY_ROLE = {role: files for role in release.ROLES}
    release.COPY_ROOTS = ('src/doxagent/trade_execution', 'src/doxagent/exit_strategy')
    release.ENV_BY_ROLE = {role: {'DOXAGENT_BUILD_COMMIT': commit} for role in release.ROLES}
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA


if __name__ == '__main__':
    main()
