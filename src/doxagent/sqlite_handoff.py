"""Startup-only guard for an interrupted explicit SQLite file replacement."""

import json
from pathlib import Path


def assert_ready(path):
    path = Path(path).resolve()
    receipt = path.with_name(path.name + ".lean-maintenance.json")
    if receipt.exists():
        state = json.loads(receipt.read_text(encoding="utf-8"))
        if state.get("stage") not in {"COMPLETE", "ABORTED"}:
            raise RuntimeError(
                "Unfinished SQLite handoff; recover the receipt before starting writers: "
                + str(receipt)
            )
