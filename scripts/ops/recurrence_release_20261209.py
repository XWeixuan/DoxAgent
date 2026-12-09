"""Narrow recurrence repair overlays on each current production image."""
import sys,hashlib
from pathlib import Path
import dynamic_ownership_release as release
OWNER=Path('/var/lib/doxagent/releases/storage_release.py')
SHA='dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb'
if __name__=='__main__':
 role=sys.argv.pop(1)
 name,paths={
 'body':('v2-content-enrichment',['publisher_http.py','technology_sources.py','biopharma_sources.py','biopharma_body.py','sec_edgar/http.py']),
 'collector':('v2-message-collector',['collection_plane/worker.py','collection_plane/lean_store.py','publisher_http.py','technology_sources.py','biopharma_sources.py','premium_publishers.py','mobility_datacenter_parsers.py','sec_edgar/http.py']),
 'wire':('v2-message-collector',['newswire_listing.py']),
 }[role]
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
 original=release.git
 release.git=lambda commit,path:OWNER.read_bytes() if path=='scripts/ops/storage_release.py' else original(commit,path)
 release.ROLES=[name];release.FILES_BY_ROLE={name:['src/doxagent/message_bus_v2/'+p for p in paths]}
 release.main()
 assert hashlib.sha256(OWNER.read_bytes()).hexdigest()==SHA
