"""Narrow IR collector/API overlay, using the canonical component owner."""
import dynamic_ownership_release as release
import sys

release.FILES_BY_ROLE = {
    'v2-message-collector': [
        'src/doxagent/message_bus_v2/' + path for path in [
            'collection_plane/worker.py', 'collection_plane/store.py',
            'collection_plane/observability.py', 'corporate_ir/http.py',
            'corporate_ir/parsers.py', 'corporate_ir/snowflake.py', 'corporate_ir/catalog.py',
            'rss_http_race.py',
        ]
    ],
    'v2-api': ['src/doxagent/message_bus_v2/collection_plane/observability.py'],
    'v2-content-enrichment': ['src/doxagent/message_bus_v2/corporate_ir/http.py'],
}
release.ROLES = ['v2-message-collector', 'v2-api']

if __name__ == '__main__':
    if '--collector-only' in sys.argv:
        sys.argv.remove('--collector-only')
        release.ROLES = ['v2-message-collector']
    if '--body-only' in sys.argv:
        sys.argv.remove('--body-only')
        release.ROLES = ['v2-content-enrichment']
    release.main()
