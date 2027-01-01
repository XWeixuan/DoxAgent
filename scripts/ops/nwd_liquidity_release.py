"""Scheduler-only NWD delta, verified against the accepted source baseline."""

import hashlib
import subprocess
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "8e31258d4"
OLD = ["src/doxagent/nwd/" + n for n in ("factory.py", "repository.py", "service.py")]
NEW = [
    "src/doxagent/nwd/" + n
    for n in ("liquidity.py", "liquidity_batch.py", "liquidity_collect.py", "liquidity_audit.py")
]


if __name__ == "__main__":
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda c, p: (
        OWNER.read_bytes() if p == "scripts/ops/storage_release.py" else original(c, p)
    )
    release.ROLES = ["v2-scheduler"]
    release.FILES_BY_ROLE = {"v2-scheduler": OLD + NEW}
    release.ENV_BY_ROLE = {"v2-scheduler": {"DOXAGENT_NWD_LIQUIDITY_ENABLED": "true"}}

    def verify(role, path, candidate):
        if path in OLD:
            actual = subprocess.check_output(
                ["docker", "exec", "doxagent-v2-v2-scheduler-1", "cat", "/app/" + path]
            )
            assert actual.replace(b"\r\n", b"\n") == original(BASE, path).replace(b"\r\n", b"\n"), (
                path
            )
        return candidate.replace(b"\r\n", b"\n")

    release.SOURCE_TRANSFORM = verify
    release.main()
