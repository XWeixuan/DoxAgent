"""Give only Google RSS its verified fixed HTTP route."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector', 'v2-content-enrichment']
    release.FILES_BY_ROLE = {'v2-message-collector': [
        'src/doxagent/message_bus_v2/adapters.py',
    ], 'v2-content-enrichment': ['src/doxagent/content_enrichment/service.py']}
    release.main()
