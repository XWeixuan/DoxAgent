"""Publish only reviewed source fixes over each role's current immutable image."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector', 'v2-message-bus', 'v2-content-enrichment', 'v2-api']
    release.FILES = ['src/doxagent/message_bus_v2/' + name for name in (
        'fintech_sources.py', 'industry_sources.py', 'source_catalog.json',
        'bloomberg_latest.py', 'bloomberg_realtime.py', 'technology_sources.py', 'public_listing.py',
        'defense_sources.py')]
    release.main()
