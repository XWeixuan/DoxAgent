"""Release only the publisher/IR files on each currently accepted role image."""

import dynamic_ownership_release as release

if __name__ == "__main__":
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.FILES = [
        "src/doxagent/message_bus_v2/" + p
        for p in ["biopharma_sources.py", "biopharma_parsers.py", "source_catalog.json",
                  "corporate_ir/catalog.py", "corporate_ir/schema.py", "corporate_ir/parsers.py",
                  "corporate_ir/body.py", "corporate_ir/biopharma.py"]
    ] + ["scripts/ops/configure_biopharma_expansion.py"]
    release.main()
