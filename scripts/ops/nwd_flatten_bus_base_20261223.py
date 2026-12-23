"""Compact the immutable accepted Bus image, never a running container filesystem."""

import hashlib
import importlib.util
import json
import subprocess
import time
from pathlib import Path

ROOT = Path("/var/lib/doxagent/releases")
OWNER = ROOT / "storage_release.py"
OWNER_SHA = "dad70241b26fb1e95818141f68d0c0a81ef6e4d2d232aab48d0d7ee978ac70fb"
BASE = "sha256:c1a6f325c38cf8ac1056f00ef459210467215f83f4581b8ebbf160c89789e8b0"
NAME = "nwd-dedup-flat-base-20261223"
TAG = "doxagent-v2:nwd-dedup-compact-base-20261223"


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def main():
    assert hashlib.sha256(OWNER.read_bytes()).hexdigest() == OWNER_SHA
    spec = importlib.util.spec_from_file_location("owner", OWNER)
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    with owner.lock(ROOT):
        original = json.loads(run("docker", "image", "inspect", BASE))[0]
        cfg = original["Config"]
        assert set(cfg) <= {"User", "Env", "Cmd", "WorkingDir", "Labels", "ArgsEscaped"}
        assert original["Os"] == "linux"
        container = json.loads(run("docker", "inspect", NAME))[0]
        assert container["Image"] == BASE and container["State"]["Status"] == "created"
        args = ["docker", "import"]
        for key, instruction in [("User", "USER"), ("WorkingDir", "WORKDIR"), ("Cmd", "CMD")]:
            if value := cfg.get(key):
                args += [
                    "--change",
                    instruction + " " + (json.dumps(value) if isinstance(value, list) else value),
                ]
        for value in cfg.get("Env", []):
            k, v = value.split("=", 1)
            args += ["--change", "ENV " + k + "=" + json.dumps(v)]
        for key, value in cfg.get("Labels", {}).items():
            args += ["--change", "LABEL " + json.dumps(key) + "=" + json.dumps(value)]
        exporting = subprocess.Popen(["docker", "export", NAME], stdout=subprocess.PIPE)
        try:
            flat = subprocess.check_output(
                [*args, "-", TAG], stdin=exporting.stdout, text=True
            ).strip()
        finally:
            exporting.stdout.close()
        assert exporting.wait() == 0
        imported = json.loads(run("docker", "image", "inspect", flat))[0]
        for key in cfg:
            if key == "ArgsEscaped":  # Windows-only legacy flag; Linux uses the unchanged argv.
                continue
            assert cfg[key] == imported["Config"].get(key), key
        probe = (
            "import hashlib,json,pathlib,importlib.metadata as m;"
            "p=pathlib.Path('/app/src');print(json.dumps(dict("
            "files={str(f.relative_to(p)):hashlib.sha256(f.read_bytes()).hexdigest() "
            "for f in p.rglob('*') if f.is_file() and '__pycache__' not in f.parts},"
            "packages=sorted((d.metadata['Name'],d.version) for d in m.distributions()))))"
        )
        actual = run("docker", "exec", "doxagent-v2-v2-message-bus-1", "python", "-c", probe)
        check = run(
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--cpus",
            ".5",
            "--memory",
            "512m",
            "--memory-swap",
            "512m",
            "--entrypoint",
            "python",
            flat,
            "-c",
            probe,
        )
        assert json.loads(actual) == json.loads(check), "Accepted code/dependencies differ"
        receipt = dict(
            baseline=BASE,
            image=flat,
            original_layers=len(original["RootFS"]["Layers"]),
            compact_layers=len(imported["RootFS"]["Layers"]),
            config_equal=True,
            files=len(json.loads(check)["files"]),
            packages=len(json.loads(check)["packages"]),
            probe_sha256=hashlib.sha256(check.encode()).hexdigest(),
        )
        owner.atomic(ROOT / "nwd-dedup-compact-base-20261223.json", receipt)
        state = json.loads((ROOT / "state.json").read_text())
        if flat not in state.setdefault("owned_images", []):
            state["owned_images"].append(flat)
        state.setdefault("candidates", []).append(dict(image=flat, expires=time.time() + 48 * 3600))
        owner.atomic(ROOT / "state.json", state)
        print(json.dumps(receipt))


if __name__ == "__main__":
    main()
