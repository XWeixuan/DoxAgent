"""Follow-up SEC transport proof overlay on the accepted four-file repair."""
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import dynamic_ownership_release as release

BASE = '57cd52cef6aa02f9b985cdd8e2fc0b2f4c6002a1'
EXPECTED = {
    'src/doxagent/message_bus_v2/sec_edgar/latest.py': '2a388fe6bdd667f9f778aa1929147cb66dd46bb4c7754ea7615e85f2b6e31953',
}
OWNER = Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA = 'dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'


def transform(role, path, desired):
    raw = subprocess.check_output(['docker', 'exec', 'doxagent-v2-'+role+'-1', 'cat', '/app/'+path])
    normalized = raw.replace(b'\r\n', b'\n')
    assert hashlib.sha256(normalized).hexdigest() == EXPECTED[path], path
    patch = subprocess.check_output(['sudo', '-u', 'ubuntu', 'git', '-C', str(release.REPO),
                                     'diff', BASE, COMMIT, '--', path])
    assert patch
    with tempfile.TemporaryDirectory(dir=release.ROOT, prefix='sources-20261230-') as directory:
        target = Path(directory)/path
        target.parent.mkdir(parents=True)
        target.write_bytes(normalized)
        subprocess.run(['git', 'apply', '--check', '-'], input=patch, cwd=directory, check=True)
        subprocess.run(['git', 'apply', '--whitespace=nowarn', '-'], input=patch, cwd=directory, check=True)
        result = target.read_bytes()
        assert result == desired.replace(b'\r\n', b'\n')
        return result.replace(b'\n', b'\r\n') if raw.count(b'\r\n') == raw.count(b'\n') and b'\r\n' in raw else result


if __name__ == '__main__':
    COMMIT = sys.argv[sys.argv.index('--commit')+1]
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda commit, path: OWNER.read_bytes() if path == 'scripts/ops/storage_release.py' else original(commit, path)
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': list(EXPECTED)}
    release.COPY_ROOTS = ('src/doxagent',)
    release.SOURCE_TRANSFORM = transform
    release.main()
