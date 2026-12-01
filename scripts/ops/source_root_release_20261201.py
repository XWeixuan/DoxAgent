"""Collector-only HTTP capacity, query and verified ticker-route repair."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector', 'v2-content-enrichment']
    release.FILES_BY_ROLE = {'v2-message-collector': ['src/doxagent/message_bus_v2/' + f for f in [
        'industry_sources.py', 'publisher_http.py', 'adapters.py', 'market_sources.py', 'market_locators.py']]}
    release.FILES_BY_ROLE['v2-message-collector'] += ['src/doxagent/ibkr_data_sources.py', 'src/doxagent/message_bus_v2/ibkr_news.py', 'src/doxagent/message_bus_v2/sec_edgar/adapter.py']
    release.FILES_BY_ROLE['v2-message-collector'].append('src/doxagent/message_bus_v2/materials_sources.py')
    release.FILES_BY_ROLE['v2-content-enrichment'] = ['src/doxagent/message_bus_v2/materials_sources.py']
    release.main()
