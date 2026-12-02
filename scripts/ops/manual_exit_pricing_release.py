"""Executor-only manual LMT pricing overlay; retain all accepted live fixes."""

import dynamic_ownership_release as release

release.ROLES = ["v2-executor"]
release.FILES = [
    "src/doxagent/trade_execution/" + name
    for name in ("management.py", "strategy.py", "executor.py", "cli.py")
]

if __name__ == "__main__":
    release.main()
