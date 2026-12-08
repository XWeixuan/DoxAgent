"""Small role batches on the actual images, using the installed canonical Owner."""
import hashlib
import sys
import dynamic_ownership_release as release
from source_recovery_release_20261208 import OWNER,OWNER_SHA


if __name__=='__main__':
    batch=sys.argv.pop(1)
    role,files={
        'body':('v2-content-enrichment',['src/doxagent/content_enrichment/extractor.py']),
        'collector':('v2-message-collector',['src/doxagent/message_bus_v2/'+p for p in
            ['public_listing.py','technology_sources.py','barrons_listing.py']]),
        'quota':('v2-message-collector',['src/doxagent/message_bus_v2/'+p for p in
            ['adapters.py','scheduler.py','rss_http_race.py']]),
        'control':('v2-message-collector',['src/doxagent/message_bus_v2/collection_plane/'+p for p in
            ['worker.py','lean_store.py']]),
    }[batch]
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
    original_git=release.git
    release.git=lambda commit,path:OWNER.read_bytes() if path=='scripts/ops/storage_release.py' else original_git(commit,path)
    release.ROLES=[role];release.FILES_BY_ROLE={role:files}
    if batch in {'collector','quota','control'}:
        release.ENV_BY_ROLE={role:{
            'DOXAGENT_SOURCE_BARRONS_HTTP_ROUTES':'sg-standard-1,de-standard-1,tr-standard-1,jp-standard-6',
            'DOXAGENT_SOURCE_BARRONS_EXIT_INTERVAL_SECONDS':'1'}}
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==OWNER_SHA
