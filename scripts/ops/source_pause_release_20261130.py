"""Overlay only repaired modules, preserving each deployed component's base."""
import dynamic_ownership_release as release

if __name__=='__main__':
    release.ROLES=['v2-api','v2-message-collector','v2-content-enrichment','v2-message-bus','v2-web','v2-site-access']
    release.FILES=[
        'src/doxagent/api_v2/bus.py','src/doxagent/api_v2/source_catalog.py',
        'src/doxagent/message_bus_v2/collection_plane/observability.py',
        'src/doxagent/message_bus_v2/collection_plane/store.py',
        'src/doxagent/message_bus_v2/biopharma_sources.py',
        'src/doxagent/message_bus_v2/public_listing.py',
        'src/doxagent/message_bus_v2/http_routes.py',
        'src/doxagent/message_bus_v2/corporate_ir/schema.py',
        'src/doxagent/message_bus_v2/corporate_ir/parsers.py',
        'src/doxagent/message_bus_v2/corporate_ir/http.py',
        'src/doxagent/message_bus_v2/corporate_ir/body.py',
        'src/doxagent/site_strategy/runtime.py',
        'src/doxagent/message_bus_v2/barrons_sources.py',
    ]
    paths=release.FILES
    release.FILES_BY_ROLE={
        'v2-api':paths[:3],
        'v2-message-collector':[p for p in paths if '/api_v2/' not in p and '/site_strategy/' not in p],
        'v2-content-enrichment':[p for p in paths if any(v in p for v in ['biopharma_sources.py','http_routes.py','corporate_ir/'])],
        'v2-message-bus':[p for p in paths if 'corporate_ir/' in p],
        'v2-site-access':['src/doxagent/site_strategy/runtime.py','src/doxagent/message_bus_v2/barrons_sources.py'],
    }
    release.main()
