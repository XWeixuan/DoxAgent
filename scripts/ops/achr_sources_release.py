"""Release ACHR sources on existing role images without touching other services."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2", "src/doxagent/content_enrichment")
    release.FILES = [
        "src/doxagent/message_bus_v2/" + name
        for name in (
            "aviation_sources.py",
            "aviation_http.py",
            "aviation_parsers.py",
            "aviation_body.py",
            "technology_sources.py",
            "technology_body.py",
            "defense_sources.py",
            "public_listing.py",
            "manifests.py",
            "polling_cadence.py",
            "service.py",
            "source_catalog.json",
            "corporate_ir/catalog.py",
            "corporate_ir/parsers.py",
            "corporate_ir/body.py",
        )
    ] + [
        "src/doxagent/content_enrichment/quality.py",
        "scripts/ops/configure_achr_sources.py",
        "scripts/ops/accept_achr_sources.py",
    ]
    release.main()
