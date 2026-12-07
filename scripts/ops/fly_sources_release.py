"""Publish only FLY source capabilities over each accepted role image."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.FILES = [
        "src/doxagent/message_bus_v2/" + p
        for p in (
            "fly_sources.py",
            "fly_parsers.py",
            "fly_http.py",
            "fly_body.py",
            "aviation_sources.py",
            "space_sources.py",
            "defense_sources.py",
            "defense_body.py",
            "biopharma_sources.py",
            "public_listing.py",
            "technology_sources.py",
            "technology_body.py",
            "manifests.py",
            "polling_cadence.py",
            "source_catalog.json",
            "corporate_ir/catalog.py",
            "corporate_ir/schema.py",
            "corporate_ir/body.py",
        )
    ] + ["scripts/ops/configure_fly_sources.py", "scripts/ops/accept_fly_sources.py"]
    release.main()
