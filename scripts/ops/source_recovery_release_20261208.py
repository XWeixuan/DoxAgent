"""One-module Collector overlay; retain the installed release Owner and capacity."""
import hashlib
from pathlib import Path
import dynamic_ownership_release as release

OWNER = Path('/var/lib/doxagent/releases/storage_release.py')
OWNER_SHA = '8f1d608eb9e95b5e08af3e816161cde2bdc4f6fd1422043c34a0a02073366889'


if __name__ == '__main__':
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA, 'Owner changed: inspect before release'
    original_git=release.git
    # Use the canonical installed Owner, not the repository's older copy.
    release.git=lambda commit,path: OWNER.read_bytes() if path=='scripts/ops/storage_release.py' else original_git(commit,path)
    release.ROLES=['v2-message-collector']
    release.FILES_BY_ROLE={'v2-message-collector':['src/doxagent/message_bus_v2/sec_edgar/http.py']}
    release.ENV_BY_ROLE={'v2-message-collector':{
        'DOXAGENT_SOURCE_BARRONS_HTTP_ROUTES':'sg-standard-1,de-standard-1,tr-standard-1,jp-standard-6',
        'DOXAGENT_SOURCE_BARRONS_EXIT_INTERVAL_SECONDS':'1'}}
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
