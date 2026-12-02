"""Release publisher files on accepted role images via the existing locked owner."""

import sys

import dynamic_ownership_release as release

if __name__ == "__main__":
    commit = sys.argv[sys.argv.index("--commit") + 1]
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.FILES = [
        "src/doxagent/message_bus_v2/" + name
        for name in (
            "premium_publishers.py",
            "newswire_sources.py",
            "manifests.py",
            "polling_cadence.py",
            "source_catalog.json",
            "source_identity.py",
        )
    ] + [
        "src/doxagent/content_enrichment/native.py",
        "src/doxagent/content_enrichment/extractor.py",
        "scripts/ops/configure_premium_publishers.py",
        "scripts/ops/observe_premium_publisher_feeds.py",
    ]
    release.ENV_BY_ROLE = {role: {"DOXAGENT_BUILD_COMMIT": commit} for role in release.ROLES}
    release.main()
