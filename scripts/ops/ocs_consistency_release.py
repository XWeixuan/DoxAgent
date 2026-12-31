"""Role-scoped OCS consistency release. No schema, account or strategy changes."""

import os
import subprocess
import time

import dynamic_ownership_release as owner

PREFIX = "src/doxagent/"
JOURNAL = PREFIX + "persistent_runtime_v2/journal.py"
owner.ROLES = ["v2-scheduler", "v2-executor"]
owner.COPY_ROOTS = ("src/doxagent",)
owner.FILES_BY_ROLE = {
    "v2-executor": [JOURNAL] + [
        PREFIX + "trade_execution/" + module + ".py"
        for module in ("worker", "executor", "portfolio", "recovery", "repository",
                       "ibkr_session", "risk_budget", "target_execution")
    ],
    "v2-scheduler": [JOURNAL, PREFIX + "persistent_runtime_v2/fast_execution.py"],
}

# Compare to an independently verified signed broker inventory, not just a count.
QUIET = """
import json, sqlite3, sys
from datetime import datetime, timezone, timedelta
db = sqlite3.connect('file:/data/runtime/runtime.sqlite3?mode=ro',uri=True,timeout=.2)
db.execute('PRAGMA query_only=ON')
db.execute('BEGIN')
now = datetime.now(timezone.utc)
def value(ns,key):
    row=db.execute("SELECT payload FROM runtime_values WHERE namespace=? AND key=?",(ns,key)).fetchone()
    return json.loads(row[0]) if row else {}
rev=value("execution_account_profiles","LIVE")
account=db.execute("select account from te_profiles where revision=? and environment='LIVE'",(rev,)).fetchone()[0]
conn=value("execution_connections",rev)
assert conn.get("status")=="CONNECTED" and now-datetime.fromisoformat(conn["checked_at"]) < timedelta(seconds=75)
assert value("execution_version","LIVE/"+account)["version"]==2
assert not value("execution_recovery",account)
assert value("trade_execution","event_cursor")==db.execute('select max(id) from te_events').fetchone()[0]
for sql in (
    "select 1 from te_attempts where state not in ('SETTLED','NOT_SENT') limit 1",
    "select 1 from runtime_values where namespace='execution_event_gaps' limit 1",
    "select 1 from runtime_values where namespace='trade_intents' and json_extract(payload,'$.status') in ('READY','UNKNOWN') limit 1",
):
    assert not db.execute(sql).fetchone(), 'unsettled work'
jobs={r[0]:json.loads(r[1]) for r in db.execute("select id,payload from te_jobs where state not in ('DONE','FAILED')")}
for j in jobs.values():
    assert j['leg']=='EXIT' and j['state'] in ('READY','WAIT_MAIN') and not j.get('exit_requested_at')
    assert datetime.fromisoformat(j['due_at'])>now+timedelta(minutes=15)
held={}
for (raw,) in db.execute("select payload from te_lots where cast(json_extract(payload,'$.remaining_qty') as real)<>0"):
    lot=json.loads(raw)
    assert lot['account']==account and any(j.get('leg_id',j['execution_id'])==lot['id'] for j in jobs.values())
    assert datetime.fromisoformat(lot['scheduled_exit'])>now+timedelta(minutes=15)
    key=str(lot['con_id'])
    held[key]=held.get(key,0)+lot['sign']*lot['remaining_qty']
assert held==json.loads(sys.argv[1]), 'position drift'
print("quiet",len(jobs),"future exits",len(held),"verified contracts")
"""


def before(role, manifest, directory):
    if not 6 <= time.localtime().tm_min % 30 <= 19:
        raise RuntimeError("defer until next release window")
    subprocess.run(
        ["docker", "exec", "doxagent-v2-v2-executor-1", "python", "-c",
         QUIET, os.environ["VERIFIED_INVENTORY"]],
        timeout=12, check=True,
    )


if __name__ == "__main__":
    owner.BEFORE_ROLE = before
    owner.main()
