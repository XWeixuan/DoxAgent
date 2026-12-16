"""Executor-only quote recovery overlay, with the obsolete PAPER data route removed."""

import json

import dynamic_ownership_release as release

release.ROLES = ["v2-executor"]
release.FILES = [
    "src/doxagent/trade_execution/" + name
    for name in (
        "data_session.py",
        "ibkr_session.py",
        "market_data.py",
        "executor.py",
        "worker.py",
    )
]


def main():
    config = json.loads((release.ROOT / "compose.current.json").read_text())
    environment = config["services"]["v2-executor"]["environment"]
    sources = json.loads(environment["IBKR_DATA_SOURCES_JSON"])
    live = [source for source in sources if source["name"] == "live-data"]
    if len(live) != 1 or "realtime" not in live[0].get("capabilities", []):
        raise RuntimeError("expected exactly one existing LIVE data route")
    release.ENV_BY_ROLE = {"v2-executor": {"IBKR_DATA_SOURCES_JSON": json.dumps(live)}}
    release.main()


if __name__ == "__main__":
    main()
