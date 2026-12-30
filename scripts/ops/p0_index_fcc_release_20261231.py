"""Apply only the P0 HTTP repair over each component's installed source tree."""
import hashlib
import sys

import dynamic_ownership_release as release
import index_changes_release_20261230 as delta


if __name__ == "__main__":
    assert hashlib.sha256(delta.OWNER.read_bytes()).hexdigest() == delta.OWNER_SHA
    delta.BASE = "062d1114d431f2a8a3c1e882c80a5a656e70c27a"
    delta.COMMIT = sys.argv[sys.argv.index("--commit") + 1]
    original_git = release.git
    release.git = lambda commit, path: (
        delta.OWNER.read_bytes() if path == "scripts/ops/storage_release.py"
        else original_git(commit, path)
    )
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.FILES_BY_ROLE = {
        role: ["src/doxagent/message_bus_v2/" + name for name in ("index_changes.py", "space_http.py")]
        for role in release.ROLES
    }
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.SOURCE_TRANSFORM = delta.transform
    release.main()
    assert hashlib.sha256(delta.OWNER.read_bytes()).hexdigest() == delta.OWNER_SHA
