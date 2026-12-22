"""NWD-only immutable overlays over accepted roles, using the installed Release Owner."""

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "c60b2bed13596b64bc30f2c7b164ec311d89b6fc"
BUS_BASE = "eb2eced3c05ab30c34c24e5f7f69ff29eb6ddd1ba2ba610793142b03a1ced7ba"


def normalized(raw):
    return raw.replace(b"\r\n", b"\n")


def main():
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    commit = sys.argv[sys.argv.index("--commit") + 1]
    original = release.git
    release.git = lambda c, p: (
        OWNER.read_bytes() if p == "scripts/ops/storage_release.py" else original(c, p)
    )
    modules = original(commit, "src/doxagent/nwd/__init__.py")
    assert modules
    files = (
        subprocess.check_output(
            [
                "sudo",
                "-u",
                "ubuntu",
                "git",
                "-C",
                str(release.REPO),
                "ls-tree",
                "-r",
                "--name-only",
                commit,
                "--",
                "src/doxagent/nwd",
            ]
        )
        .decode()
        .splitlines()
    )
    files = [p for p in files if not p.endswith("securities.unclassified.json")]
    release.ROLES = [
        "v2-message-collector",
        "v2-message-bus",
        "v2-delivery",
        "v2-api",
        "v2-web",
        "codex-worker",
        "v2-scheduler",
    ]
    release.FILES_BY_ROLE = {
        "v2-message-collector": ["src/doxagent/message_bus_v2/press_streams.py"],
        "v2-message-bus": files
        + ["src/doxagent/message_bus_v2/live.py", "src/doxagent/message_bus_v2/live_repository.py"],
        "v2-delivery": [
            "src/doxagent/trade_execution/intake.py",
            "src/doxagent/persistent_runtime_v2/trade_output.py",
        ],
        "v2-api": files
        + [
            "src/doxagent/api_v2/app.py",
            "src/doxagent/api_v2/nwd.py",
            "src/doxagent/api_v2/wire_schema.json",
        ],
        "codex-worker": [
            "src/doxagent/codex_worker/schema.py",
            "src/doxagent/codex_worker/sdk_runtime.py",
        ],
        "v2-scheduler": files
        + [
            "src/doxagent/runtime_scheduler/v2.py",
            "src/doxagent/persistent_runtime_v2/trade_output.py",
            "src/doxagent/trade_execution/intake.py",
            "src/doxagent/codex_worker/schema.py",
        ],
    }
    release.COPY_ROOTS = ("src/doxagent/nwd",)
    release.ENV_BY_ROLE = {
        r: {"DOXAGENT_NWD_INSTALLED": "true"} for r in ("v2-api", "v2-scheduler")
    }
    script = release.ROOT / ("nwd-overlay-" + commit[:12] + ".py")
    script.write_bytes(original(commit, "scripts/nwd/prepare_bus_overlay.py"))
    spec = importlib.util.spec_from_file_location("nwd_overlay", script)
    overlay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(overlay)

    def transform(role, path, candidate):
        exists = (
            subprocess.run(
                [
                    "sudo",
                    "-u",
                    "ubuntu",
                    "git",
                    "-C",
                    str(release.REPO),
                    "cat-file",
                    "-e",
                    BASE + ":" + path,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
        if not exists:
            return candidate
        actual = normalized(
            subprocess.check_output(
                ["docker", "exec", "doxagent-v2-" + role + "-1", "cat", "/app/" + path]
            )
        )
        if role == "v2-message-bus" and path.endswith("/live_repository.py"):
            assert hashlib.sha256(actual).hexdigest() == BUS_BASE, "Bus role baseline changed"
            return overlay.overlay(actual.decode()).encode()
        assert actual == normalized(original(BASE, path)), (
            role + ": unreviewed production delta: " + path
        )
        return candidate

    release.SOURCE_TRANSFORM = transform
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA


if __name__ == "__main__":
    main()
