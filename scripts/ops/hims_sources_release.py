"""Add HIMS capabilities to each current accepted role image; no other service restart."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.FILES = [
        "src/doxagent/message_bus_v2/" + p
        for p in (
            "hims_sources.py",
            "hims_parsers.py",
            "hims_http.py",
            "hims_body.py",
            "biopharma_sources.py",
            "biopharma_http.py",
            "biopharma_body.py",
            "public_listing.py",
            "technology_sources.py",
            "technology_body.py",
            "manifests.py",
            "polling_cadence.py",
            "source_catalog.json",
            "corporate_ir/catalog.py",
            "corporate_ir/biopharma.py",
            "corporate_ir/body.py",
        )
    ] + ["scripts/ops/configure_hims_sources.py", "scripts/ops/accept_hims_sources.py"]
    release.main()
