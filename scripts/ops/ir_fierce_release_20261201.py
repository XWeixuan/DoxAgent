"""Finish the verified IR selector and child-admission timer repairs."""
import dynamic_ownership_release as release

if __name__=='__main__':
    release.ROLES=['v2-message-collector','v2-content-enrichment','v2-message-bus']
    release.FILES_BY_ROLE={
        'v2-message-collector':['src/doxagent/message_bus_v2/public_listing.py','src/doxagent/message_bus_v2/corporate_ir/parsers.py'],
        'v2-content-enrichment':['src/doxagent/message_bus_v2/corporate_ir/parsers.py'],
        'v2-message-bus':['src/doxagent/message_bus_v2/corporate_ir/parsers.py'],
    }
    release.main()
