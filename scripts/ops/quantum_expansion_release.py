"""Narrow immutable source overlays on the currently accepted production role images."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.FILES = [
        "src/doxagent/message_bus_v2/" + name
        for name in (
            "quantum_sources.py",
            "quantum_parsers.py",
            "technology_sources.py",
            "technology_body.py",
            "public_listing.py",
            "rss_http_race.py",
            "energy_catalog.py",
            "energy_sources.py",
            "materials_parsers.py",
            "manifests.py",
            "polling_cadence.py",
            "service.py",
            "source_catalog.json",
            "collection_plane/worker.py",
            "corporate_ir/coordinator.py",
            "corporate_ir/catalog.py",
            "corporate_ir/schema.py",
            "corporate_ir/parsers.py",
            "corporate_ir/http.py",
            "corporate_ir/quantum.py",
        )
    ] + ["scripts/ops/configure_quantum_expansion.py", "scripts/ops/accept_quantum_sources.py"]
    release.main()
