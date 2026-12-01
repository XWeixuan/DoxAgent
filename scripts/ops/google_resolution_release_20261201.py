"""Release only Google's measured wrapper-resolution HTTP route."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-content-enrichment']
    release.FILES_BY_ROLE = {'v2-content-enrichment': [
        'src/doxagent/content_enrichment/service.py',
    ]}
    release.main()
