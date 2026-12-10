"""Publish the Fast Lane delta on accepted images through the existing release owner."""

import argparse
import copy
import hashlib
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

ROOT = Path("/var/lib/doxagent/releases")
REPO = Path("/home/ubuntu/doxagent")
RUNTIME_FILES = [
    "src/doxagent/persistent_runtime_v2/" + name + ".py"
    for name in (
        "coordinator",
        "factory",
        "fast_execution",
        "fast_lane",
        "fast_race",
        "openai_platform",
        "service",
        "trade_output",
        "w3",
        "w3_consensus",
        "w3_execution",
        "w3_models",
        "w3_threads",
        "worker_receipts",
    )
]
ROLE_FILES = {
    "codex-worker": [
        "src/doxagent/codex_worker/" + name
        for name in ("sdk_runtime.py", "w3_ready.py", "deepseek_model.json")
    ],
    "v2-scheduler": RUNTIME_FILES + ["src/doxagent/settings.py"],
}


def call(*args):
    return subprocess.check_output(args)


def git(*args):
    return call("sudo", "-u", "ubuntu", "git", "-C", str(REPO), *args)


def inspect(role):
    return json.loads(call("docker", "inspect", "doxagent-v2-" + role + "-1"))[0]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("build", "deploy"))
    parser.add_argument("--commit", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--enable-trading", action="store_true",
                        help="Enable real intent output for new Fast Cases after acceptance")
    args = parser.parse_args()
    os.umask(0o077)
    directory = ROOT / ("fast-lane-" + args.commit[:12])
    directory.mkdir(exist_ok=True)
    owner_path = directory / "owner.py"
    owner_path.write_bytes(git("show", args.commit + ":scripts/ops/storage_release.py"))
    spec = importlib.util.spec_from_file_location("owner", owner_path)
    owner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(owner)
    with owner.lock(ROOT):
        state = json.loads((ROOT / "state.json").read_bytes())
        config = json.loads((ROOT / "compose.current.json").read_bytes())
        if args.action == "build":
            native = json.loads((args.runtime / "manifest.json").read_bytes())
            assert native["upstream_version"] == "0.172.0"
            assert native["w3_persistent_fork_cache_affinity_v1"] is True
            assert native["storage_local_root_exit"] is True
            assert native["w3_lean_harness_v1"] is True
            assert native["w3_business_guidance_v2"] is True
            assert native["fast_lane_openrouter_v1"] is True
            assert (
                native["fast_lane_patch_sha256"]
                == hashlib.sha256(
                    git(
                        "show",
                        args.commit + ":deploy/codex-patches/fast-lane-openrouter-0.172.0.patch",
                    )
                ).hexdigest()
            )
            assert (
                native["business_guidance_patch_sha256"]
                == hashlib.sha256(
                    git(
                        "show",
                        args.commit + ":deploy/codex-patches/w3-business-guidance-v2-0.172.0.patch",
                    )
                ).hexdigest()
            )
            assert (
                native["lean_harness_patch_sha256"]
                == hashlib.sha256(
                    git("show", args.commit + ":deploy/codex-patches/w3-lean-harness-0.172.0.patch")
                ).hexdigest()
            )
            assert (
                native["cache_affinity_patch_sha256"]
                == hashlib.sha256(
                    git(
                        "show",
                        args.commit + ":deploy/codex-patches/persistent-fork-cache-0.172.0.patch",
                    )
                ).hexdigest()
            )
            for name, expected in [
                ("codex", native["binary_sha256"]),
                ("codex-code-mode-host", native["companions"]["codex-code-mode-host"]["sha256"]),
            ]:
                assert digest(args.runtime / name) == expected
            manifest = dict(
                commit=args.commit,
                compose_command=state["compose_base_command"],
                components={},
                baseline={},
            )
            receipt = dict(commit=args.commit, base=args.base, native=native, roles={})
            for role, paths in ROLE_FILES.items():
                changed = set(
                    git("diff", "--name-only", args.base, args.commit, "--", *paths)
                    .decode()
                    .splitlines()
                )
                paths = [path for path in paths if path in changed]
                if not paths:
                    continue
                existing = set(
                    git("ls-tree", "-r", "--name-only", args.base, "--", *paths)
                    .decode()
                    .splitlines()
                )
                patch = git("diff", args.base, args.commit, "--", *paths)
                assert patch
                info = inspect(role)
                assert info["Image"] == state["components"][role]["current"]["image"]
                context = directory / role
                context.mkdir(exist_ok=True)
                for path in paths:
                    if path not in existing:
                        continue
                    packet = call("docker", "cp", info["Id"] + ":/app/" + path, "-")
                    with tarfile.open(fileobj=io.BytesIO(packet)) as archive:
                        content = archive.extractfile(archive.getmembers()[0]).read()
                    target = context / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    # Some accepted overlays contain CRLF Python files. Normalize
                    # copied candidate sources so the reviewed LF patch can apply.
                    target.write_bytes(content.replace(b"\r\n", b"\n"))
                (context / "change.patch").write_bytes(patch)
                subprocess.run(["git", "apply", "--check", "change.patch"], cwd=context, check=True)
                subprocess.run(["git", "apply", "change.patch"], cwd=context, check=True)
                hashes = {path: digest(context / path) for path in paths}
                target = context / "native"
                target.mkdir(exist_ok=True)
                for name in ("codex", "codex-code-mode-host", "manifest.json", "LICENSE.codex"):
                    output = target / name
                    if not output.exists():
                        try:
                            os.link(args.runtime / name, output)
                        except OSError:
                            shutil.copy2(args.runtime / name, output)
                check = (
                    "import hashlib,json,pathlib,importlib.metadata as m;expected="
                    + repr(hashes)
                    + ";"
                    'assert all(hashlib.sha256(open("/app/"+p,"rb").read()).hexdigest()==h for p,h in expected.items());'
                    'assert m.version("openai-codex")==m.version("openai-codex-cli-bin")=="0.172.0";'
                    'r=pathlib.Path("/opt/doxagent/codex-runtime");v=json.loads((r/"manifest.json").read_bytes());'
                    'assert v["w3_persistent_fork_cache_affinity_v1"] is True;'
                    'assert v["storage_local_root_exit"] is True;'
                    'assert v["w3_lean_harness_v1"] is True;'
                    'assert v["w3_business_guidance_v2"] is True;'
                    'from doxagent.codex_worker.w3_harness import PROFILE,require_native;assert PROFILE=="w3-lean-v2";require_native(r/"codex");'
                    'assert v["binary_sha256"]==' + repr(native["binary_sha256"]) + ";"
                    'assert v["companions"]["codex-code-mode-host"]["sha256"]=='
                    + repr(native["companions"]["codex-code-mode-host"]["sha256"])
                    + ";"
                    'assert hashlib.file_digest((r/"codex").open("rb"),"sha256").hexdigest()==v["binary_sha256"];'
                    'assert hashlib.file_digest((r/"codex-code-mode-host").open("rb"),"sha256").hexdigest()==v["companions"]["codex-code-mode-host"]["sha256"];'
                    "from doxagent.settings import DoxAgentSettings;assert DoxAgentSettings().w3_ready_sol==6;"
                    'print("FAST_LANE_SOURCE_NATIVE_OK")'
                )
                base = "doxagent-fast-lane:base-" + info["Image"][7:19]
                subprocess.run(["docker", "tag", info["Image"], base], check=True)
                recipe = [
                    "FROM " + base,
                    "USER root",
                    "LABEL org.opencontainers.image.revision=" + args.commit,
                ]
                recipe += ["COPY --chmod=0644 " + path + " /app/" + path for path in paths]
                recipe += [
                    "COPY native/ /opt/doxagent/codex-runtime/",
                    "RUN chmod 0755 /opt/doxagent/codex-runtime/codex /opt/doxagent/codex-runtime/codex-code-mode-host",
                    "RUN python -m compileall -q --invalidation-mode checked-hash "
                    + " ".join("/app/" + p for p in paths if p.endswith(".py")),
                    "USER " + (info["Config"].get("User") or "root"),
                    "RUN python -c " + shlex.quote(check),
                ]
                (context / "Dockerfile").write_text("\n".join(recipe) + "\n")
                tag = "doxagent-fast-lane:" + args.commit[:12] + "-" + role
                subprocess.run(["docker", "build", "-t", tag, str(context)], check=True)
                image = (
                    call("docker", "image", "inspect", "--format", "{{.Id}}", tag).decode().strip()
                )
                candidate = copy.deepcopy(config["services"][role])
                candidate["image"] = image
                candidate.setdefault("environment", {})["DOXAGENT_W3_READY_SOL"] = "6"
                if role == "v2-scheduler":
                    # Preserve admission; explicit accepted cutover affects new Cases only.
                    candidate["environment"].setdefault("DOXAGENT_FAST_LANE_ENABLED", "false")
                    candidate["environment"].setdefault("DOXAGENT_FAST_LANE_TICKERS", "CGEM,GPCR,PRAX,RGNX,XENE,ABSI,IVA,KOD")
                    candidate["environment"].setdefault("DOXAGENT_FAST_LANE_SOURCE_IDS", "corporate_ir_press_releases,sec_edgar,synoptic_prnewswire,ibkr_broadtape_press")
                    if args.enable_trading:
                        candidate["environment"]["DOXAGENT_FAST_LANE_SHADOW_ONLY"] = "false"
                candidate["checks"] = [
                    ["docker", "exec", "doxagent-v2-" + role + "-1", "python", "-c", check]
                ]
                manifest["components"][role] = candidate
                manifest["baseline"][role] = dict(
                    image=info["Image"], config=config["services"][role]
                )
                receipt["roles"][role] = dict(image=image, base=info["Image"], hashes=hashes)
                state.setdefault("owned_images", []).append(image)
                state.setdefault("candidates", []).append(
                    dict(image=image, expires=time.time() + 48 * 3600)
                )
            owner.atomic(ROOT / "state.json", state)
            owner.atomic(directory / "manifest.private.json", manifest)
            owner.atomic(directory / "build.json", receipt)
        else:
            manifest = json.loads((directory / "manifest.private.json").read_bytes())
            for role, baseline in manifest["baseline"].items():
                assert inspect(role)["Image"] == baseline["image"], "role changed since build"
                assert config["services"][role] == baseline["config"], (
                    "role config changed since build"
                )
            for name in ("state.json", "compose.current.json"):
                (directory / (name + ".before.private")).write_bytes((ROOT / name).read_bytes())
            owner.reconcile = lambda *_: {"deferred": "normal host resource timer"}
            owner.deploy(ROOT, state, manifest)
            receipt = dict(commit=args.commit, roles=list(manifest["components"]), at=time.time())
            owner.atomic(directory / "deploy.json", receipt)
        print(json.dumps(receipt), flush=True)


if __name__ == "__main__":
    main()
