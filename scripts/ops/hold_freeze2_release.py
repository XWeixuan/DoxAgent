"""Hold Freeze2 overlay. Keep each service's own accepted base, including Delivery."""

import subprocess

import dynamic_ownership_release as release

T = "src/doxagent/trade_execution/"
X = "src/doxagent/exit_strategy/"
PLAN = T + "planning.py"
REPO = T + "repository.py"
DELIVERY_BASE = "5a56f4de46760ac4d45dbc7f8a4c0137be8d84a2"


def admission_only(role, path, raw):
    if role != "v2-delivery" or path != REPO:
        return raw
    # Delivery does not own broker callbacks. Carry only the admission delta.
    live = subprocess.check_output(
        ["docker", "exec", "doxagent-v2-v2-delivery-1", "cat", "/app/" + path]
    )
    if live != release.git(DELIVERY_BASE, path):
        raise RuntimeError("Delivery base changed. Review before rebuilding.")
    start = b"            from doxagent.exit_strategy.schema import ExitPolicy, DynamicExitPolicy"
    end = b'            policy = model.model_dump(mode="json")'
    for data in (live, raw):
        if data.count(start) != 1 or data.count(end) != 1:
            raise ValueError("Ambiguous admission block")
    return (
        live[: live.index(start)] + raw[raw.index(start) : raw.index(end)] + live[live.index(end) :]
    )


if __name__ == "__main__":
    release.ROLES = ["v2-executor", "v2-delivery", "v2-scheduler", "v2-api", "v2-web"]
    release.FILES_BY_ROLE = {
        "v2-executor": [
            PLAN,
            REPO,
            T + "executor.py",
            T + "groups.py",
            T + "ibkr_session.py",
            T + "worker.py",
            X + "hold.py",
            X + "hold_runtime.py",
            X + "market.py",
            X + "repository.py",
            X + "runner.py",
            X + "schema.py",
        ],
        "v2-delivery": [
            PLAN,
            REPO,
            X + "schema.py",
            X + "repository.py",
            X + "hold.py",
            T + "groups.py",
        ],
        "v2-scheduler": [PLAN],
        "v2-api": [PLAN, "src/doxagent/api_v2/wire_schema.json"],
    }
    release.SOURCE_TRANSFORM = admission_only
    release.COPY_ROOTS = ("src",)
    release.main()
