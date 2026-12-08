"""Release only the ENTRY spread predicate on the current Executor image."""
import sys

import dynamic_ownership_release as release

release.ROLES = ["v2-executor"]
release.FILES_BY_ROLE = {"v2-executor": ["src/doxagent/trade_execution/strategy.py"]}

if __name__ == "__main__":
    commit = sys.argv[sys.argv.index("--commit") + 1]
    release.ENV_BY_ROLE = {"v2-executor": {"DOXAGENT_BUILD_COMMIT": commit}}
    release.main()
