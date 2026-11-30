"""Give only Google RSS its verified fixed HTTP route."""
import dynamic_ownership_release as release

if __name__ == '__main__':
    release.ROLES = ['v2-message-collector']
    release.FILES_BY_ROLE = {'v2-message-collector': [
        'src/doxagent/message_bus_v2/adapters.py',
    ]}
    release.main()
