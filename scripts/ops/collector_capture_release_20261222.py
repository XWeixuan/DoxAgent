"""Five-file Collector overlay, guarded against divergent live role source."""
import ast
import hashlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA = 'dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
BASE = '79ee7722d648563ed3803e71d52761ff04a21402'
ROLE = 'v2-message-collector'
FILES = ['src/doxagent/message_bus_v2/'+p for p in (
    'collection_plane/worker.py','collection_plane/lean_store.py',
    'press_streams.py','x_official.py','storage_lane.py')]


if __name__ == '__main__':
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda commit, path: OWNER.read_bytes() if path == 'scripts/ops/storage_release.py' else original(commit, path)
    commit = sys.argv[sys.argv.index('--commit')+1]
    if sys.argv[1] == 'build':
        for path in FILES:
            actual = subprocess.check_output(['docker','exec','doxagent-v2-'+ROLE+'-1','cat','/app/'+path])
            allowed = [original(c,path) for c in (BASE,commit)]
            assert any(ast.dump(ast.parse(actual.decode())) == ast.dump(ast.parse(raw.decode())) for raw in allowed), path+' differs from reviewed role baseline'
    release.ROLES = [ROLE]
    release.FILES_BY_ROLE = {ROLE:FILES}
    # Bounded RAM-only diagnostics; expiry disables collection without a second restart.
    release.ENV_BY_ROLE = {ROLE:{'DOXAGENT_SOURCE_ACCEPTANCE_UNTIL':(datetime.now(timezone.utc)+timedelta(minutes=24)).isoformat()}}
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
