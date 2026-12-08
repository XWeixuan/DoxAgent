"""Publish only changed source modules over the currently accepted role images."""
import hashlib
import sys
import dynamic_ownership_release as release
from source_recovery_release_20261208 import OWNER,OWNER_SHA

if __name__=='__main__':
    role=sys.argv.pop(1)
    files={
      'api':('v2-api',['source_catalog.json','retired_sources.py','space_sources.py','fly_sources.py','hims_sources.py']),
      'body':('v2-content-enrichment',['hims_sources.py']),
      'collector':('v2-message-collector',['hims_sources.py','hims_parsers.py','fly_sources.py','space_sources.py','retired_sources.py','source_catalog.json']),
    }
    name,paths=files[role]
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
    original=release.git
    release.git=lambda commit,path:OWNER.read_bytes() if path=='scripts/ops/storage_release.py' else original(commit,path)
    release.ROLES=[name]
    release.FILES_BY_ROLE={name:['src/doxagent/message_bus_v2/'+p for p in paths]}
    # ENV stays exactly as the current role image/accepted compose, including Barron's.
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
