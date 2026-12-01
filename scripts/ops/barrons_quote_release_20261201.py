"""Site Access only: retain a valid quote origin after an API-only denial."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-site-access']
    release.FILES_BY_ROLE = {'v2-site-access': [
        'src/doxagent/site_strategy/runtime.py',
        'src/doxagent/message_bus_v2/barrons_sources.py',
    ]}
    release.main()
