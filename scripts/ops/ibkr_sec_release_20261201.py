"""Final collector-only connection recovery and SEC proof overlay."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': [
        'src/doxagent/ibkr_data_sources.py',
        'src/doxagent/message_bus_v2/ibkr_news.py',
        'src/doxagent/message_bus_v2/sec_edgar/adapter.py',
    ]}
    release.main()
