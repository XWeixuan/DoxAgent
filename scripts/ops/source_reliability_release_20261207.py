"""Publish each source batch as a narrow overlay on the current role image."""
import sys
import dynamic_ownership_release as release

PACKAGES = {
    'barrons': ['barrons_listing.py', 'collection_plane/worker.py'],
    'industry_routes': ['public_listing.py'],
    'fcc': ['space_fcc.py', 'public_listing.py'],
}

if __name__ == '__main__':
    package = sys.argv.pop(1)
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': [
        'src/doxagent/message_bus_v2/'+p for p in PACKAGES[package]
    ]}
    release.main()
