"""Publish only completed-listing lifecycle and validation corrections."""
import dynamic_ownership_release as release

if __name__=='__main__':
    release.ROLES=['v2-message-collector','v2-site-access']
    release.FILES_BY_ROLE={
        'v2-message-collector':['src/doxagent/message_bus_v2/scheduler.py','src/doxagent/message_bus_v2/collection_plane/worker.py','src/doxagent/message_bus_v2/defense_sources.py'],
        'v2-site-access':['src/doxagent/site_strategy/verification.py'],
    }
    release.main()
