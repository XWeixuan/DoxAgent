"""Bounded read-only acceptance; no body hydration, site requests or DB writes."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta


def main():
    now = datetime.now(UTC)
    db = sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA query_only=ON')
    grouped = {}
    for row in db.execute('SELECT source_id,binding_id,unit,head_json FROM units WHERE required=1'):
        head = json.loads(row['head_json'])
        item = grouped.setdefault(row['source_id'], {'required_units': 0, 'succeeded': 0, 'errors': {}, 'last_success_at': None})
        item['required_units'] += 1
        item['succeeded'] += head.get('status') == 'succeeded'
        code = head.get('last_error_code')
        if code:
            item['errors'][code] = item['errors'].get(code, 0) + 1
        if head.get('last_success_at'):
            item['last_success_at'] = max(item['last_success_at'] or '', head['last_success_at'])
    start = (now - timedelta(minutes=5)).isoformat()
    cycles = [dict(row) for row in db.execute(
        "SELECT source_id,status,reason,count(*) AS n FROM cycles WHERE dispatch_at>=? AND status!='SCHEDULE' GROUP BY source_id,status,reason", (start,))]
    print(json.dumps({'at': now.isoformat(), 'window_start': start, 'sources': grouped, 'cycles': cycles}))
    db.close()


if __name__ == '__main__':
    main()
