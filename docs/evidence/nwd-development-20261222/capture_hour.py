"""Bounded, read-only production evidence; stdout contains only public articles/metrics."""
import json
import sqlite3
import time
import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path

from doxagent.v2_read.native_content import NativeContent

path = Path('/data/bus/bus.sqlite3')
codec = NativeContent(path)
db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)
db.row_factory = sqlite3.Row
db.execute('PRAGMA query_only=ON')
parser = argparse.ArgumentParser()
parser.add_argument('--since')
parser.add_argument('--hours', type=int, default=1)
args = parser.parse_args()
until = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
since = datetime.fromisoformat(args.since.replace('Z', '+00:00')) if args.since else until - timedelta(hours=args.hours)
until = since + timedelta(hours=args.hours)
deadline = time.monotonic() + 20
db.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
sources = ['businesswire_massive','prnewswire_massive','globenewswire_massive',
           'access_newswire_massive','tmx_newsfile_massive','synoptic_prnewswire','ibkr_broadtape_press']
rows = db.execute('SELECT article_key,source_id,input_ref,result_ref,first_seen_at,initial_result_at,'
                  'initial_request_at,outcome,fetch_total,full_total FROM live_articles '
                  'WHERE first_seen_at>=? AND first_seen_at<? AND source_id IN (' + ','.join('?' for _ in sources) + ') '
                  'ORDER BY first_seen_at LIMIT 10000',
                  (since.isoformat(), until.isoformat(), *sources)).fetchall()
assert len(rows) < 10000, 'window truncated'
articles = []
for row in rows:
    if row['source_id'] not in sources:
        continue
    item = {k: row[k] for k in row.keys() if not k.endswith('_ref')}
    for key, name in [('input_ref','message'),('result_ref','result')]:
        item[name] = codec.decode(codec.decode(json.loads(row[key]))) if row[key] else None
    articles.append(item)
print(json.dumps(dict(since=since.isoformat(), until=until.isoformat(), complete=True,
                     total_bus_articles=len(rows), articles=articles), ensure_ascii=False))
