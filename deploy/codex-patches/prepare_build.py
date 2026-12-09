"""Normalize the upstream release's local versions and record the built artifact."""

import hashlib
import json
import platform
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path



def normalize_release_lock(source):
    workspace = source / "codex-rs"
    version = tomllib.loads((workspace / "Cargo.toml").read_text())["workspace"]["package"][
        "version"
    ]
    lock = workspace / "Cargo.lock"
    blocks = lock.read_text().split("[[package]]")
    for i, block in enumerate(blocks):
        if '\nsource = "' not in block:
            blocks[i] = re.sub(r'(?m)^version = "0\.0\.0"$', f'version = "{version}"', block)
    lock.write_text("[[package]]".join(blocks))


def manifest(source, patch, output):
    def digest(path):
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()

    version = tomllib.loads((source / "codex-rs/Cargo.toml").read_text())["workspace"]["package"]["version"]
    value = dict(
        schema_version=1,
        capability="w3-time-awareness-v1",
        upstream_version=version,
        upstream_commit=subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip(),
        patch_sha256=digest(patch),
        storage_log_patch_sha256=digest(patch.with_name(f'storage-log-policy-{version}.patch')),
        storage_local_root_exit=True,
        w3_persistent_fork_cache_affinity_v1=True,
        w3_lean_harness_v1=True,
        w3_business_guidance_v2=True,
        fast_lane_openrouter_v1=True,
        fast_lane_patch_sha256=digest(patch.with_name("fast-lane-openrouter-0.172.0.patch")),
        business_guidance_patch_sha256=digest(patch.with_name("w3-business-guidance-v2-0.172.0.patch")),
        lean_harness_patch_sha256=digest(patch.with_name("w3-lean-harness-0.172.0.patch")),
        cache_affinity_patch_sha256=digest(patch.with_name("persistent-fork-cache-0.172.0.patch")),
        cargo_lock_sha256=digest(source / "codex-rs/Cargo.lock"),
        binary_sha256=digest(output / "codex"),
        companions={
            "codex-code-mode-host": {
                "sha256": digest(output / "codex-code-mode-host"),
                "source": os.environ.get("DOX_NATIVE_COMPANION_SOURCE", "same pinned upstream build"),
            }
        },
        symbols_sha256=None,
        packaging="release debug=0; strip --strip-unneeded; no duplicate debug export",
        architecture=platform.machine(),
        rustc=subprocess.check_output(["rustc", "--version"], text=True).strip(),
        build_command=os.environ.get("DOX_NATIVE_BUILD_COMMAND", "cargo build --locked --release -p codex-cli -p codex-code-mode-host --bins"),
        lock_preparation="upstream local workspace versions only; third-party pins unchanged",
    )
    (output / "manifest.json").write_text(json.dumps(value, indent=2) + "\n")


if __name__ == "__main__":
    if sys.argv[1] == "normalize":
        normalize_release_lock(Path(sys.argv[2]))
    else:
        manifest(*(Path(p) for p in sys.argv[2:]))
