"""Reuse the existing browser channel batch and SDK BODY callback owners."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': [
        'src/doxagent/message_bus_v2/' + name for name in
        ['industry_sources.py', 'scheduler.py', 'ibkr_news.py']
    ]}
    release.main()
