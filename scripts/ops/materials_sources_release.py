"""Bounded overlays on current accepted roles, including IR schema readers."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = [
        "v2-api",
        "v2-message-collector",
        "v2-message-bus",
        "v2-content-enrichment",
        "v2-initialization",
        "v2-o4",
    ]
    release.FILES = [
        "src/doxagent/message_bus_v2/corporate_ir/body.py",
        "src/doxagent/message_bus_v2/corporate_ir/catalog.py",
        "src/doxagent/message_bus_v2/corporate_ir/http.py",
        "src/doxagent/message_bus_v2/corporate_ir/parsers.py",
        "src/doxagent/message_bus_v2/corporate_ir/schema.py",
        "src/doxagent/message_bus_v2/energy_body.py",
        "src/doxagent/message_bus_v2/energy_catalog.py",
        "src/doxagent/message_bus_v2/energy_sources.py",
        "src/doxagent/message_bus_v2/manifests.py",
        "src/doxagent/message_bus_v2/polling_cadence.py",
        "src/doxagent/message_bus_v2/public_listing.py",
        "src/doxagent/message_bus_v2/publisher_http.py",
        "src/doxagent/message_bus_v2/securities_body.py",
        "src/doxagent/message_bus_v2/service.py",
        "src/doxagent/message_bus_v2/source_catalog.json",
        "src/doxagent/message_bus_v2/technology_body.py",
        "src/doxagent/message_bus_v2/technology_sources.py",
        "src/doxagent/message_bus_v2/materials_sources.py",
        "src/doxagent/message_bus_v2/materials_parsers.py",
        "src/doxagent/message_bus_v2/materials_http.py",
        "src/doxagent/message_bus_v2/materials_body.py",
        "src/doxagent/message_bus_v2/corporate_ir/materials.py",
        "src/doxagent/message_bus_v2/securities_sources.py",
        "src/doxagent/message_bus_v2/securities_parsers.py",
        "src/doxagent/message_bus_v2/securities_http.py",
    ]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.main()
