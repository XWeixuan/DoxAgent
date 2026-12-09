"""Overlay shared press-stream code onto accepted role images, retain canonical Owner."""

import hashlib
import sys
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
COMMON = [
    "press_streams.py",
    "adapters.py",
    "x_official.py",
    "ibkr_news.py",
    "ibkr_identity.py",
    "manifests.py",
    "service.py",
    "source_catalog.json",
    "collection_plane/observability.py",
]
if __name__ == "__main__":
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == SHA
    original = release.git
    release.git = lambda commit, path: (
        OWNER.read_bytes() if path == "scripts/ops/storage_release.py" else original(commit, path)
    )
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    extra = {
        "v2-api": [],
        "v2-message-collector": ["collection_plane/worker.py"],
        "v2-message-bus": [],
        "v2-content-enrichment": [],
    }
    release.FILES_BY_ROLE = {
        role: ["src/doxagent/message_bus_v2/" + p for p in COMMON + extra[role]]
        for role in release.ROLES
    }
    release.FILES_BY_ROLE["v2-content-enrichment"] += [
        "src/doxagent/content_enrichment/native.py",
        "src/doxagent/content_enrichment/extractor.py",
    ]
    if "--collector-only" in sys.argv:
        sys.argv.remove("--collector-only")
        release.ROLES = ["v2-message-collector"]
        release.FILES_BY_ROLE = {
            "v2-message-collector": ["src/doxagent/message_bus_v2/press_streams.py"]
        }
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == SHA
