"""Remove NWD startup DDL without replacing other accepted role changes."""

import hashlib
import subprocess
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "4d3100d2a961c363b6bbe42172eb7c8909c853d5"


if __name__ == "__main__":
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda c, p: (
        OWNER.read_bytes() if p == "scripts/ops/storage_release.py" else original(c, p)
    )
    release.ROLES = ["v2-api", "v2-scheduler"]
    release.FILES_BY_ROLE = {
        "v2-api": ["src/doxagent/nwd/repository.py", "src/doxagent/api_v2/nwd.py"],
        "v2-scheduler": ["src/doxagent/nwd/repository.py"],
    }

    def transform(role, path, candidate):
        actual = subprocess.check_output(
            ["docker", "exec", "doxagent-v2-" + role + "-1", "cat", "/app/" + path]
        )
        assert actual.replace(b"\r\n", b"\n") == original(BASE, path).replace(b"\r\n", b"\n"), (
            role + ":" + path
        )
        return candidate

    release.SOURCE_TRANSFORM = transform
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
