"""Overlay only the four reviewed collector files on its verified live baseline."""
import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

import dynamic_ownership_release as release

BASE = 'eb85d04427b5dbc14dc790664d2635eb9d4971ee'
EXPECTED = {
    'src/doxagent/message_bus_v2/adapters.py': 'edb2f8914f9d46aec9bb349b6ab55418bb6c14133fa71896e7b5d002a4341b30',
    'src/doxagent/message_bus_v2/news_adapters.py': '3d2db04ebc2ef8361906acf5fc59e0aa227a715ea67ec133160a86a331b80d9e',
    'src/doxagent/message_bus_v2/premium_publishers.py': '1a1dcbd7e63eb6ea7649cb3366fae741fe2e8382d8e97c86ab8e1054c45d6245',
    'src/doxagent/message_bus_v2/sec_edgar/latest.py': '9f3e438fc255fb6767a7500fd0c5517b6c845aae3697eb6016087695c1e20b94',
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
