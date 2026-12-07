"""Read-only final-image samples; no model calls or trading side effects."""
import json
import math
import sqlite3
import statistics
from contextlib import closing
from datetime import UTC, datetime

START = "2026-12-07T01:25:37.904722+00:00"
RUN = "init-asts-aba5ef34fb994798966f2951cff8870a"

with closing(sqlite3.connect("file:/data/runtime/runtime.sqlite3?mode=ro", uri=True)) as db, closing(
    sqlite3.connect("file:/data/read/v2.sqlite3?mode=ro", uri=True)
) as read:
    cases = []
    # Bounded rowid tail avoids sorting the complete production Case history.
    for ticker, case_id, status, created in db.execute(
        "SELECT ticker,case_id,status,created_at FROM runtime_v2_cases ORDER BY rowid DESC LIMIT 200"
    ):
        if created < START:
            continue
        row = read.execute(
            "SELECT payload FROM object_current WHERE kind='case' AND ticker=? AND id=?",
            (ticker, case_id),
        ).fetchone()
        value = json.loads(row[0]) if row else {}
        cases.append(dict(ticker=ticker, case_id=case_id, status=status,
                          created_at=created, non_model_seconds=value.get("non_model_seconds")))
    values = sorted(x["non_model_seconds"] for x in cases
                    if isinstance(x["non_model_seconds"], (float, int)))
    metrics = dict(n=len(values), p50=statistics.median(values) if values else None,
                   p95=values[math.ceil(.95 * len(values)) - 1] if values else None)

with closing(sqlite3.connect("file:/data/initialization/control.sqlite3?mode=ro", uri=True)) as db:
    roots = []
    for key, payload in db.execute(
        "SELECT node_key,payload FROM initialization_nodes WHERE run_id=? "
        "AND node_key NOT LIKE 'cdecr.native:%'", (RUN,),
    ):
        record = json.loads(payload)
        roots.append({k: record.get(k) for k in ("key", "status", "generation", "execution_id", "error")})
    dispatches = [dict(zip(("dispatch_id", "execution_id", "status", "owner", "heartbeat"), row))
                  for row in db.execute(
                      "SELECT dispatch_id,execution_id,status,owner,heartbeat FROM cdecr_dispatches "
                      "WHERE status IN ('QUEUED','RUNNING')")]

print(json.dumps(dict(at=datetime.now(UTC).isoformat(), start=START, model_calls=0,
                      orders_sent=0, cases=cases, metrics=metrics,
                      initialization=dict(run_id=RUN, roots=roots, dispatches=dispatches))))
