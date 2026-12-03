"""Narrow source packages on each role's currently accepted image."""
import sys
import dynamic_ownership_release as release

IR = ['corporate_ir/parsers.py', 'corporate_ir/snowflake.py', 'corporate_ir/catalog.py']
WIRE = ['premium_publishers.py', 'newswire_listing.py', 'newswire_sources.py']
PACKAGES = {
    'p3_http': {role: ['publisher_http.py', 'energy_sources.py']
                for role in ['v2-message-collector', 'v2-message-bus', 'v2-initialization', 'v2-o4']},
    'p2': {role: ['news_adapters.py', 'technology_sources.py', 'public_listing.py', 'newswire_listing.py']
           for role in ['v2-message-collector', 'v2-message-bus', 'v2-initialization', 'v2-o4']},
    'p0_live': {
        'v2-message-collector': IR + WIRE,
        'v2-message-bus': IR + WIRE,
        'v2-content-enrichment': IR + WIRE + ['corporate_ir/body.py'],
    },
    'p0_history': {
        'v2-initialization': IR + WIRE + ['corporate_ir/body.py'],
        'v2-o4': IR + WIRE + ['corporate_ir/body.py'],
    },
}

if __name__ == '__main__':
    package = sys.argv.pop(1)
    release.FILES_BY_ROLE = {
        role: ['src/doxagent/message_bus_v2/' + f for f in files]
        for role, files in PACKAGES[package].items()
    }
    release.ROLES = list(release.FILES_BY_ROLE)
    release.main()
