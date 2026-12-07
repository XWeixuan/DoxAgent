"""Publish LEU/TEM/NTRA sources over the accepted role images."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.FILES = [
        "src/doxagent/content_enrichment/quality.py",
        "src/doxagent/message_bus_v2/biopharma_body.py",
        "src/doxagent/message_bus_v2/biopharma_http.py",
        "src/doxagent/message_bus_v2/biopharma_sources.py",
        "src/doxagent/message_bus_v2/corporate_ir/body.py",
        "src/doxagent/message_bus_v2/corporate_ir/catalog.py",
        "src/doxagent/message_bus_v2/corporate_ir/parsers.py",
        "src/doxagent/message_bus_v2/energy_catalog.py",
        "src/doxagent/message_bus_v2/manifests.py",
        "src/doxagent/message_bus_v2/polling_cadence.py",
        "src/doxagent/message_bus_v2/public_listing.py",
        "src/doxagent/message_bus_v2/rss_http_race.py",
        "src/doxagent/message_bus_v2/source_catalog.json",
        "src/doxagent/message_bus_v2/technology_body.py",
        "src/doxagent/message_bus_v2/technology_sources.py",
        "src/doxagent/message_bus_v2/nuclear_health_body.py",
        "src/doxagent/message_bus_v2/nuclear_health_http.py",
        "src/doxagent/message_bus_v2/nuclear_health_parsers.py",
        "src/doxagent/message_bus_v2/nuclear_health_sources.py",
        "scripts/ops/accept_nuclear_health_sources.py",
        "scripts/ops/configure_nuclear_health_sources.py",
        "scripts/ops/apply_fly_hims_leu_tem_ntra_terms.py",
    ]
    release.main()
