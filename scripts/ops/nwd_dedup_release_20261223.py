"""NWD alias delta over actual Bus/BODY roles; canonical Owner remains unchanged."""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import dynamic_ownership_release as release

OWNER = Path("/var/lib/doxagent/releases/storage_release.py")
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "8cc539bd5"
CONTENT = "src/doxagent/content_enrichment/"
FILES = {
    "v2-content-enrichment": [
        CONTENT + p
        for p in ("release_links.py", "publisher_documents.py", "quality.py", "pipeline.py")
    ],
    "v2-message-bus": [
        CONTENT + "release_links.py",
        *[
            "src/doxagent/message_bus_v2/" + p
            for p in ("advanced_deduplication.py", "live_repository.py")
        ],
        "src/doxagent/nwd/bus.py",
        "src/doxagent/nwd/dedup.py",
    ],
}


def main():
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    original = release.git
    release.git = lambda c, p: (
        OWNER.read_bytes() if p == "scripts/ops/storage_release.py" else original(c, p)
    )
    release.ROLES = list(FILES)
    release.FILES_BY_ROLE = FILES
    release.COPY_ROOTS = ("src/doxagent",)
    compact = json.loads((release.ROOT / "nwd-dedup-compact-base-20261223.json").read_text())
    actual = release.run(
        ["docker", "inspect", "--format", "{{.Image}}", "doxagent-v2-v2-message-bus-1"]
    )
    if actual == compact["baseline"]:
        assert compact["config_equal"] and compact["compact_layers"] == 1
        release.BASE_IMAGES_BY_ROLE = {"v2-message-bus": compact["image"]}
    commit = sys.argv[sys.argv.index("--commit") + 1]
    receipt = release.ROOT / ("nwd-dedup-" + commit[:12])
    receipt.mkdir(exist_ok=True, mode=0o700)

    def transform(role, path, candidate):
        result = subprocess.run(
            ["docker", "exec", "doxagent-v2-" + role + "-1", "cat", "/app/" + path],
            capture_output=True,
        )
        candidate = candidate.replace(b"\r\n", b"\n")
        if result.returncode:
            assert path.endswith(("/release_links.py", "/nwd/dedup.py"))
            assert b"No such file" in result.stderr
            return candidate
        actual = result.stdout.replace(b"\r\n", b"\n")
        if actual == candidate:
            return candidate
        base = original(BASE, path).replace(b"\r\n", b"\n")
        folder = receipt / role / path
        folder.parent.mkdir(parents=True, exist_ok=True)
        folder.with_suffix(".actual.py").write_bytes(actual)
        with tempfile.TemporaryDirectory(dir=receipt) as temporary:
            paths = [Path(temporary) / n for n in ("candidate", "base", "actual")]
            for target, data in zip(paths, (candidate, base, actual)):
                target.write_bytes(data)
            merged = subprocess.run(
                ["git", "merge-file", "-p", *map(str, paths)], capture_output=True
            )
            assert merged.returncode == 0, role + ":" + path + " has an unreviewed conflict"
        folder.write_bytes(merged.stdout)
        return merged.stdout

    release.SOURCE_TRANSFORM = transform
    release.main()
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA


if __name__ == "__main__":
    main()
