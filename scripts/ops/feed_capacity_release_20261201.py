"""Restore bounded full-content RSS and record capacity owners on real failures."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': ['src/doxagent/message_bus_v2/' + f for f in [
        'industry_sources.py', 'publisher_http.py', 'collection_plane/worker.py']]}
    release.main()
