"""Keep one endpoint's existing HTTP cooldown local to its ticker and tab."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': ['src/doxagent/message_bus_v2/industry_sources.py']}
    release.main()
