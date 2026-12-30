"""Scoped release of the two execution roles, without replaying any receipts."""
import time

import dynamic_ownership_release as owner
from ionq_release import before

PREFIX = "src/doxagent/"
owner.ROLES = ["v2-delivery", "v2-executor"]
owner.COPY_ROOTS = ("src/doxagent",)
owner.FILES_BY_ROLE = {
    "v2-delivery": [PREFIX + "execution_wake.py", PREFIX + "persistent_runtime_v2/delivery_worker.py"],
    "v2-executor": [PREFIX + "execution_wake.py"] + [
        PREFIX + "trade_execution/" + module + ".py"
        for module in ("worker", "warmup", "data_session", "market_data", "ibkr_session", "target_execution")
    ],
}
owner.BEFORE_ROLE = before


if __name__ == "__main__":
    if not 6 <= time.localtime().tm_min % 30 <= 21:
        raise RuntimeError("outside release window")
    owner.main()
