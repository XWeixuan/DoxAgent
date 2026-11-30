"""Overlay the isolated BODY cancellation fix on its current production image."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-content-enrichment']
    release.FILES = ['src/doxagent/content_enrichment/service.py']
    release.main()
