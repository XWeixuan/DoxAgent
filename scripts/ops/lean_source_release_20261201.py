"""Work-package overlays on actual running component images."""
import sys
import dynamic_ownership_release as release

PACKAGES = {
    'google': {'v2-message-collector': ['message_bus_v2/publisher_http.py']},
    'benzinga': {'v2-message-collector': ['message_bus_v2/adapters.py', 'message_bus_v2/benzinga_batch.py',
                                       'message_bus_v2/collection_plane/worker.py']},
    'barrons': {'v2-message-collector': ['message_bus_v2/barrons_listing.py', 'message_bus_v2/industry_sources.py',
                                       'message_bus_v2/collection_plane/worker.py','message_bus_v2/collection_plane/store.py']},
    'investing': {'v2-site-access': ['site_strategy/governance_models.py','site_strategy/governance_repository.py',
                                     'site_strategy/service.py','site_strategy/runtime.py']},
    'ibkr': {'v2-message-collector': ['message_bus_v2/ibkr_news.py','message_bus_v2/collection_plane/worker.py',
                                    'message_bus_v2/collection_plane/store.py']},
    'quality_metrics': {'v2-message-collector': ['message_bus_v2/toms_rss.py','message_bus_v2/publisher_http.py',
                                               'message_bus_v2/industry_sources.py'],
                        'v2-api':['api_v2/article_samples.py'],
                        'v2-site-access':['site_strategy/service.py']},
}

if __name__ == '__main__':
    package = sys.argv.pop(1)
    release.FILES_BY_ROLE = {role: ['src/doxagent/' + p for p in paths]
                             for role, paths in PACKAGES[package].items()}
    release.ROLES = list(release.FILES_BY_ROLE)
    if package == 'investing':
        release.ENV_BY_ROLE={'v2-site-access':{'DOXAGENT_SITE_ACCESS_BROWSER_MAX_PAGES':'10'}}
    release.main()
