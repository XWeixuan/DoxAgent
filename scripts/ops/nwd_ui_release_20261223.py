"""API/Web display-only NWD overlay through the installed Release Owner."""

import hashlib
import subprocess
import sys
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "594f892834b985e518c955370f2064c3e18b8266"

if __name__ == "__main__":
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda c, p: (
        OWNER.read_bytes() if p == "scripts/ops/storage_release.py" else original(c, p)
    )
    release.ROLES = ["v2-api", "v2-web"]
    release.FILES_BY_ROLE = {
        "v2-api": ["src/doxagent/api_v2/nwd.py", "src/doxagent/api_v2/nwd_view.py"]
    }

    def transform(role, path, candidate):
        if path.endswith("/nwd.py"):
            raw = subprocess.check_output(
                ["docker", "exec", "doxagent-v2-" + role + "-1", "cat", "/app/" + path]
            )
            assert raw.replace(b"\r\n", b"\n") == original(BASE, path).replace(b"\r\n", b"\n"), path
        return candidate

    release.SOURCE_TRANSFORM = transform
    if "--web-only" in sys.argv:
        sys.argv.remove("--web-only")
        release.ROLES = ["v2-web"]
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
