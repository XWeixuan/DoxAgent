"""Scoped SG deployment through the existing release owner. No order operations."""

import os
import subprocess
import time
from pathlib import Path

import dynamic_ownership_release as owner

EXEC = "src/doxagent/trade_execution/"
READ = "src/doxagent/v2_read/"
owner.ROLES = ["v2-projector", "v2-delivery", "v2-executor"]
owner.COPY_ROOTS = ("src/doxagent",)
owner.FILES_BY_ROLE = {
    "v2-projector": [
        owner.MAPPER,
        READ + "repository.py",
        READ + "projector.py",
        READ + "trade_repair.py",
        "scripts/ops/repair_execution.py",
    ],
    "v2-delivery": [
        *owner.WIRE,
        EXEC + "intake.py",
        "src/doxagent/persistent_runtime_v2/delivery_worker.py",
    ],
    "v2-executor": [*owner.WIRE]
    + [
        EXEC + name + ".py"
        for name in (
            "worker",
            "executor",
            "ibkr_session",
            "market_data",
            "target_execution",
            "repository",
        )
    ],
}
# These are source receipt coordinates, never an intent dispatch.
SCOPE = [
    "--read",
    "/data/read/serving-v4-20261018/v2.sqlite3",
    "--runtime",
    "/data/runtime/runtime.sqlite3",
    "--identity",
    "trade:case_fb2ad9bf51e24da6bd0ac031bc4a94ce",
    "--first",
    "6502595",
    "--last",
    "6525330",
    "--archive",
    "/archive",
]
QUIET = """import sqlite3
d=sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True)
d.execute('pragma query_only=ON')
for q in ["select 1 from te_jobs where state not in ('DONE','FAILED') limit 1",
          "select 1 from te_attempts where state not in ('SETTLED','NOT_SENT') limit 1",
          "select 1 from te_lots where cast(json_extract(payload,'$.remaining_qty') as real)<>0 limit 1",
          "select 1 from runtime_values where namespace='trade_intents' and json_extract(payload,'$.status') in ('READY','UNKNOWN') limit 1"]:
    if d.execute(q).fetchone():raise RuntimeError('pending trade: defer release')
"""


def guard():
    # At least five full minutes of headroom before either exclusion window.
    if not 6 <= time.localtime().tm_min % 30 <= 19:
        raise RuntimeError("outside release start window")


def before(role, manifest, directory):
    guard()
    subprocess.run(
        ["docker", "exec", "doxagent-v2-v2-executor-1", "python", "-c", QUIET],
        timeout=10,
        check=True,
    )
    if role != "v2-projector":
        return
    digest = os.environ["IONQ_REPAIR_DIGEST"]
    archive = Path(os.environ["IONQ_ARCHIVE"]).resolve(strict=True)
    if (archive / "passed").read_text() != digest or not (archive.parent / "complete").is_file():
        raise ValueError("need shadow receipt and read-store backup")
    image = manifest["components"][role]["image"]
    name = "doxagent-v2-v2-projector-1"
    subprocess.run(["docker", "stop", "-t", "15", name], check=True, timeout=30)
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--user",
                "root",
                "-v",
                "doxagent-v2_v2-data:/data",
                "-v",
                str(archive) + ":/archive",
                "--entrypoint",
                "python",
                image,
                "-B",
                "-u",
                "/app/scripts/ops/repair_execution.py",
                *SCOPE,
                "--apply-digest",
                digest,
            ],
            check=True,
        )
    except BaseException:
        subprocess.run(["docker", "start", name], check=True)
        raise


if __name__ == "__main__":
    if not 6 <= time.localtime().tm_min % 30 <= 22:
        raise RuntimeError("outside release preparation window")
    owner.BEFORE_ROLE = before
    owner.main()
