"""Publish the validated M5 prompt on the current Scheduler image."""
import hashlib
from pathlib import Path
import dynamic_ownership_release as release
import runtime_transaction_release_20261202 as flow

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "553ad62e98a26c901a8b23a6ec08bf995009cb52"

if __name__ == "__main__":
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda commit, path: (
        OWNER.read_bytes() if path == "scripts/ops/storage_release.py"
        else original(commit, path)
    )
    release.ROLES = ["v2-scheduler"]
    release.FILES_BY_ROLE = {"v2-scheduler": [
        "src/doxagent/nwd/models.py",
        "prompts/persistent_runtime_v2/nwd_w3_trade.md",
    ]}

    def verify_delta(role, path, candidate):
        if path.endswith("models.py"):
            actual = flow.actual("doxagent-v2-v2-scheduler-1", path)
            assert actual.replace(b"\r\n", b"\n") == original(BASE, path).replace(b"\r\n", b"\n")
        else:
            assert hashlib.sha256(candidate).hexdigest() == "380093192ada30d96baf730f7e7fac4225433f69bfb5bfff3ccb78acd68a3b7b"
        return candidate

    release.SOURCE_TRANSFORM = verify_delta
    release.main()
