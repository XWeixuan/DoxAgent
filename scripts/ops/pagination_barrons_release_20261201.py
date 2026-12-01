"""Overlay only bounded pagination and Barron's third native news tab."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector', 'v2-site-access', 'v2-content-enrichment', 'v2-api']
    base = 'src/doxagent/'
    release.FILES_BY_ROLE = {
        'v2-message-collector': [base + 'message_bus_v2/' + f for f in [
            'newswire_listing.py', 'bloomberg_latest.py', 'ctee.py',
            'barrons_sources.py', 'industry_sources.py', 'scheduler.py', 'manifests.py']],
        'v2-site-access': [base + f for f in ['message_bus_v2/barrons_sources.py',
            'message_bus_v2/industry_sources.py', 'site_strategy/runtime.py',
            'content_enrichment/publisher_documents.py']],
        'v2-content-enrichment': [base + 'content_enrichment/publisher_documents.py'],
        'v2-api': [base + 'message_bus_v2/source_catalog.json'],
    }
    release.main()
