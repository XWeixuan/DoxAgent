"""X01-X11 release on top of verified per-role images. No trade migration."""
import os
import subprocess
import sys

import ocs_consistency_release as ocs

owner = ocs.owner
P = ocs.PREFIX
CALENDAR = [P + "persistent_runtime_v2/calendar.py", P + "trade_execution/sessions.py"]
owner.FILES_BY_ROLE = {
    "codex-worker": [P + "codex_worker/" + name + ".py" for name in ("app", "thread_lifecycle")],
    "v2-scheduler": [P + "persistent_runtime_v2/w3_execution.py"],
    "v2-projector": [owner.MAPPER],
    "v2-delivery": [P + "persistent_runtime_v2/delivery_worker.py", *CALENDAR],
    "v2-executor": CALENDAR + [
        P + "trade_execution/" + name + ".py"
        for name in ("executor", "exit_safety", "groups", "ibkr_session", "order_control",
                     "ownership", "repository", "risk_budget", "target_execution", "worker")
    ] + [P + "exit_strategy/" + name + ".py" for name in ("hold", "hold_runtime", "repository")],
}
owner.ROLES = list(owner.FILES_BY_ROLE)

# Additional handoff guard for an existing protected group. Match the signed lots,
# saved protection and account snapshot before allowing a restart.
CHECK = ocs.QUIET + """
from decimal import Decimal
from doxagent.exit_strategy.hold import Hold
side = sqlite3.connect('file:/data/runtime/runtime.sqlite3.ib-events?mode=ro', uri=True, timeout=.2)
assert not side.execute('select 1 from queue limit 1').fetchone()
sync = json.loads(db.execute("select payload from te_sync_state where account=?", (account,)).fetchone()[0])
assert sync['complete'] and {k:Decimal(v) for k,v in sync['positions'].items() if Decimal(v)} == held
for job in jobs.values():
    assert not value("execution_exit_locks", job["id"])
for group in {j['execution_id'] for j in jobs.values()}:
    g = json.loads(db.execute('select payload from te_executions where id=?', (group,)).fetchone()[0])
    assert g['group_state']=='OPEN' and not g.get('exit_reason')
    assert not db.execute("select 1 from runtime_values where namespace='execution_exit_locks' and instr(key,?)>0 limit 1",(group,)).fetchone()
for raw, in db.execute("select payload from ts_positions where account=? and phase='ARMED'",(account,)):
    state = json.loads(raw)
    if state.get("hold_freeze2"):
        restored = Hold(state)
        assert not restored.degraded and restored.line is not None and restored.durable()==state['hold']
print("handoff verified", sync['connection_generation'])
"""


def before(role, manifest, directory):
    if not 6 <= ocs.time.localtime().tm_min % 30 <= 19:
        raise RuntimeError("defer until next release window")
    subprocess.run(["docker", "exec", "doxagent-v2-v2-executor-1", "python", "-c",
                    CHECK, os.environ["VERIFIED_INVENTORY"]], check=True, timeout=12)


if __name__ == "__main__":
    if not __debug__ or sys.flags.optimize:
        raise RuntimeError("requires assertions")
    commit = sys.argv[sys.argv.index("--commit") + 1]
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise ValueError("full release SHA required")
    owner.ENV_BY_ROLE = {role: {"DOXAGENT_BUILD_COMMIT": commit} for role in owner.ROLES}
    owner.BEFORE_ROLE = before
    owner.main()
