"""Build the official 10.53 approved dependency input under the release lock.

Run on the release host with an extracted, SHA-verified official pythonclient.
This builds images only; it does not restart a writer or send an order.
"""

import argparse
import json
import shutil
import tempfile
from pathlib import Path

from storage_release import DEFAULT_ROOT, atomic, guarded_build, lock, run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pythonclient", required=True, type=Path)
    parser.add_argument("--base", required=True)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    source = args.pythonclient.resolve(strict=True)
    if "protobuf==7.36.2" not in (source / "setup.py").read_text():
        raise ValueError("unexpected official Python dependency contract")
    with lock(args.root), tempfile.TemporaryDirectory(prefix="ibapi-1053-", dir=args.root) as tmp:
        context = Path(tmp)
        shutil.copytree(source, context / "pythonclient")
        # Tag the exact installed donor; Dockerfile FROM cannot consume a bare image ID.
        base = "doxagent-ibapi-build-base:1053"
        run(["docker", "tag", args.base, base])
        (context / "Dockerfile").write_text(f"""FROM {base} AS validated
COPY pythonclient /opt/ibapi-source
RUN uv pip install --python /app/.venv/bin/python /opt/ibapi-source \\
 && uv pip check --python /app/.venv/bin/python \\
 && python -c "from ibapi.order import Order; import importlib.metadata as m; assert m.version('ibapi')=='1053.1'; assert hasattr(Order(),'includeEarly')"
FROM scratch AS approved
COPY --from=validated /app/.venv/lib/python3.11/site-packages/ibapi /app/.venv/lib/python3.11/site-packages/ibapi
COPY --from=validated /app/.venv/lib/python3.11/site-packages/ibapi-1053.1.dist-info /app/.venv/lib/python3.11/site-packages/ibapi-1053.1.dist-info
""")
        for target, tag in [
            ("validated", "doxagent-ibapi-validated:1053.01-900d44ca"),
            ("approved", "doxagent-ibapi:1053.01-900d44ca"),
        ]:
            guarded_build(
                [
                    "docker",
                    "build",
                    "--target",
                    target,
                    "-t",
                    tag,
                    "--label",
                    "doxagent.owner=doxagent",
                    "--label",
                    "doxagent.role=approved-input",
                    ".",
                ],
                cwd=context,
            )
        state_file = args.root / "state.json"
        if state_file.exists():
            state = json.loads(state_file.read_text())
            identity = run(
                [
                    "docker",
                    "image",
                    "inspect",
                    "doxagent-ibapi:1053.01-900d44ca",
                    "--format",
                    "{{.Id}}",
                ]
            )
            if not any(hold["image"] == identity for hold in state.get("holds", [])):
                state.setdefault("holds", []).append(
                    dict(
                        image=identity,
                        reason="approved IBKR 10.53 official build input",
                        until=None,
                    )
                )
            if identity not in state.setdefault("owned_images", []):
                state["owned_images"].append(identity)
            atomic(state_file, state)
        print(
            json.dumps(
                dict(
                    version="1053.1",
                    protobuf="7.36.2",
                    installer_sha256="900d44ca088b4d80deb9003bd5cc481e54d543d819201095563e741065aeb3bb",
                    image=run(
                        [
                            "docker",
                            "image",
                            "inspect",
                            "doxagent-ibapi:1053.01-900d44ca",
                            "--format",
                            "{{.Id}}",
                        ]
                    ),
                )
            )
        )


if __name__ == "__main__":
    main()
