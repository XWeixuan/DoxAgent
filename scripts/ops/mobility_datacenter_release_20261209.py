"""Narrow source overlays; preserve installed Owner, current role bases and runtime capacity."""

import hashlib

import dynamic_ownership_release as release
from source_recovery_release_20261208 import OWNER, OWNER_SHA

COMMON = [
    "execution_capacity.py",
    "retired_sources.py",
    "space_sources.py",
    "fly_sources.py",
    "hims_sources.py",
    "mobility_datacenter_sources.py",
    "mobility_datacenter_parsers.py",
    "mobility_datacenter_http.py",
    "mobility_datacenter_body.py",
    "technology_sources.py",
    "manifests.py",
    "polling_cadence.py",
    "biopharma_sources.py",
    "public_listing.py",
    "source_catalog.json",
    "corporate_ir/catalog.py",
    "corporate_ir/schema.py",
    "corporate_ir/parsers.py",
]
if __name__ == "__main__":
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA, (
        "Release Owner changed; inspect it"
    )
    original = release.git
    release.git = lambda commit, path: (
        OWNER.read_bytes() if path == "scripts/ops/storage_release.py" else original(commit, path)
    )
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    extras = {
        "v2-api": ["corporate_ir/http.py"],
        "v2-message-collector": ["corporate_ir/http.py", "collection_plane/worker.py"],
        "v2-message-bus": ["corporate_ir/http.py"],
        "v2-content-enrichment": [
            "corporate_ir/http.py",
            "corporate_ir/body.py",
            "technology_body.py",
        ],
    }
    release.FILES_BY_ROLE = {
        role: ["src/doxagent/message_bus_v2/" + f for f in COMMON + extras[role]]
        for role in release.ROLES
    }
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
