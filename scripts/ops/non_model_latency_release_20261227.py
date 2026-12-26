"""Promote only latency changes, from each role's own live base image."""
import hashlib
import sys
from pathlib import Path

import dynamic_ownership_release as release


OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"


def main():
    installed = OWNER.read_bytes()
    if hashlib.sha256(installed).hexdigest() != OWNER_SHA:
        raise RuntimeError("Recheck the installed release owner")
    original = release.git
    release.git = lambda rev, path: (
        installed if path == "scripts/ops/storage_release.py" else original(rev, path)
    )
    commit = sys.argv[sys.argv.index("--commit") + 1]
    release.FILES_BY_ROLE = {
        "v2-scheduler": [
            "src/doxagent/persistent_runtime_v2/journal.py",
            "src/doxagent/persistent_runtime_v2/w3_threads.py",
            "src/doxagent/persistent_runtime_v2/w3_execution.py",
            "src/doxagent/persistent_runtime_v2/worker_receipts.py",
            "src/doxagent/persistent_runtime_v2/message_pin.py",
            "src/doxagent/persistent_runtime_v2/service.py",
            "src/doxagent/persistent_runtime_v2/fast_execution.py",
            "src/doxagent/persistent_runtime_v2/coordinator.py",
            "src/doxagent/persistent_runtime_v2/repository.py",
            "src/doxagent/v2_control/repository.py",
        ],
        "v2-delivery": [
            "src/doxagent/persistent_runtime_v2/journal.py",
            "src/doxagent/persistent_runtime_v2/delivery_worker.py",
            "src/doxagent/trade_execution/intake.py",
            "src/doxagent/trade_execution/repository.py",
        ],
        "v2-executor": [
            "src/doxagent/persistent_runtime_v2/journal.py",
            "src/doxagent/trade_execution/executor.py",
            "src/doxagent/trade_execution/worker.py",
            "src/doxagent/trade_execution/repository.py",
            "src/doxagent/exit_strategy/runner.py",
            "src/doxagent/exit_strategy/repository.py",
        ],
    }
    release.ROLES = list(release.FILES_BY_ROLE)
    release.COPY_ROOTS = ("src/doxagent",)
    release.ENV_BY_ROLE = {role: {"DOXAGENT_BUILD_COMMIT": commit} for role in release.ROLES}
    release.main()


if __name__ == "__main__":
    main()
