"""Publish only this expansion's reviewed deltas over each role's existing files."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "8dc01c856"
COMMON = [
    "index_changes.py",
    "manifests.py",
    "technology_sources.py",
    "public_listing.py",
    "source_catalog.json",
    "body_results.py",
]

original_git = release.git


def transform(role, path, desired):
    # New modules are copied; existing modules receive only the committed diff.
    # In particular, keep the production SEC catalog entry and per-role routes.
    base = subprocess.run(
        ["sudo", "-u", "ubuntu", "git", "-C", str(release.REPO), "show", BASE + ":" + path],
        capture_output=True,
    )
    if base.returncode:
        if path.endswith("/index_changes.py"):
            return desired
        raise ValueError("release baseline file missing: " + path)
    patch = subprocess.check_output(
        ["sudo", "-u", "ubuntu", "git", "-C", str(release.REPO), "diff", BASE, COMMIT, "--", path]
    )
    current = subprocess.check_output(
        ["docker", "exec", "doxagent-v2-" + role + "-1", "cat", "/app/" + path]
    )
    if path.endswith("/source_catalog.json"):
        baseline, target, live = (json.loads(v) for v in (base.stdout, desired, current))
        for sid, definition in target["sources"].items():
            before = baseline["sources"].get(sid)
            if before == definition:
                continue
            if before is None:
                assert sid not in live["sources"] or live["sources"][sid] == definition
                live["sources"][sid] = definition
            else:
                for field, value in definition.items():
                    if value != before.get(field):
                        assert live["sources"][sid].get(field) == before.get(field)
                        live["sources"][sid][field] = value
        return (json.dumps(live, ensure_ascii=False, indent=2) + "\n").encode()
    with tempfile.TemporaryDirectory(dir=release.ROOT, prefix="index-delta-") as temporary:
        target = Path(temporary) / path
        target.parent.mkdir(parents=True)
        target.write_bytes(current.replace(b"\r\n", b"\n"))
        forward = subprocess.run(
            ["git", "apply", "--check", "-"], input=patch, cwd=temporary, capture_output=True
        )
        if forward.returncode:
            # A partial/follow-up release can already contain this exact delta.
            # Require all hunks in reverse, retaining unrelated live changes.
            subprocess.run(
                ["git", "apply", "--reverse", "--check", "-"],
                input=patch,
                cwd=temporary,
                check=True,
            )
            return target.read_bytes()
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "-"], input=patch, cwd=temporary, check=True
        )
        return target.read_bytes()


if __name__ == "__main__":
    import sys

    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    COMMIT = sys.argv[sys.argv.index("--commit") + 1]
    release.git = lambda commit, path: (
        OWNER.read_bytes()
        if path == "scripts/ops/storage_release.py"
        else original_git(commit, path)
    )
    release.ROLES = ["v2-api", "v2-message-collector", "v2-message-bus", "v2-content-enrichment"]
    release.FILES_BY_ROLE = {
        r: [
            "src/doxagent/message_bus_v2/" + n
            for n in COMMON + (["technology_body.py"] if r == "v2-content-enrichment" else [])
        ]
        for r in release.ROLES
    }
    # Merge the reviewed file tree in one layer; long-lived role bases are deep.
    release.COPY_ROOTS = ("src/doxagent/message_bus_v2",)
    release.SOURCE_TRANSFORM = transform
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
