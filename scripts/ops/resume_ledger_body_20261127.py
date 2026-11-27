"""One-time bounded capability recovery after the verified Ledger egress repair."""
import argparse
import json
import os
from pathlib import Path

from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import utc_now
from doxagent.settings import DoxAgentSettings


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    with repo._connect() as db:
        rows = db.execute("SELECT article_key,input_revision,last_error FROM live_articles "
            "WHERE source_id='ledgerinsights_news' AND state='READY' AND last_error='technology_http_403' "
            "AND first_seen_at>='2026-11-27T15:00:00' ORDER BY first_seen_at LIMIT 8").fetchall()
    if not args.apply:
        print(json.dumps({'apply': False, 'selected': len(rows)}))
        return
    os.umask(0o077)
    backup = Path('/data/bus/ledger-body-resume-20261127.private.json')
    if not backup.exists():
        backup.write_text(json.dumps([list(r) for r in rows]))
    changed = 0
    with repo.transaction() as db:
        for key, revision, error in rows:
            changed += db.execute("UPDATE live_articles SET state='FETCH_DUE',due_at=?,attempt=0,"
                "fetch_round=0,execution_spent_ms=0,first_fetch_at=NULL,ready_since=NULL,"
                "work_kind='capability_resume',attempts_json='[]',next_check_at=NULL "
                "WHERE article_key=? AND input_revision=? AND state='READY' AND last_error=?",
                (utc_now().isoformat(), key, revision, error)).rowcount
    print(json.dumps({'apply': True, 'resumed': changed, 'ordinary_recheck_enabled': repo.body_recheck_enabled}))


if __name__ == '__main__':
    main()
