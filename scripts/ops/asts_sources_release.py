"""Publish space source additions on the currently accepted role images."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.FILES = [
        "src/doxagent/message_bus_v2/" + p
        for p in (
            "space_sources.py",
            "space_parsers.py",
            "space_http.py",
            "space_fcc.py",
            "space_icfs.py",
            "space_body.py",
            "space_inspection.py",
            "space_verizon.py",
            "aviation_sources.py",
            "technology_sources.py",
            "technology_body.py",
            "public_listing.py",
            "manifests.py",
            "polling_cadence.py",
            "service.py",
            "source_catalog.json",
            "corporate_ir/astspacemobile.py",
            "corporate_ir/catalog.py",
            "corporate_ir/parsers.py",
            "corporate_ir/body.py",
            "corporate_ir/schema.py",
            "corporate_ir/http.py",
        )
    ] + [
        "scripts/ops/configure_asts_sources.py",
        "scripts/ops/accept_asts_sources.py",
        "scripts/ops/apply_asts_achr_monitoring_terms.py",
    ]
    release.main()
