"""Publish each source batch as a narrow overlay on the current role image."""
import sys
import dynamic_ownership_release as release

PACKAGES = {
    'barrons': ['barrons_listing.py', 'collection_plane/worker.py'],
    'industry_routes': ['public_listing.py', 'space_sources.py'],
    'fcc_deadline': ['public_listing.py'],
    'ticker_rss_context': ['technology_sources.py'],
    'fcc': ['space_fcc.py', 'space_sources.py', 'space_http.py', 'technology_sources.py', 'energy_sources.py',
            'collection_plane/worker.py', 'collection_plane/lean_store.py'],
}

if __name__ == '__main__':
    package = sys.argv.pop(1)
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': [
        'src/doxagent/message_bus_v2/'+p for p in PACKAGES[package]
    ]}
    if package=='industry_routes':
        release.ROLES=['v2-content-enrichment','v2-message-collector']
        release.FILES_BY_ROLE['v2-content-enrichment']=['src/doxagent/message_bus_v2/space_sources.py']
    if package=='fcc':
        release.ROLES=['v2-content-enrichment','v2-message-collector']
        release.FILES_BY_ROLE['v2-content-enrichment']=['src/doxagent/message_bus_v2/energy_sources.py']
    release.main()
