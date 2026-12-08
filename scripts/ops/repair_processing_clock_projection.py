"""Bounded one-shot replay of recent native clocks; no Stream or checkpoint reset."""
import argparse
import json
import sqlite3
from datetime import datetime,timezone
from pathlib import Path

def replay(database,since,until,*,apply=False):
    uri=Path(database).resolve().as_uri()+'?mode='+('rw' if apply else 'ro')
    db=sqlite3.connect(uri,uri=True,timeout=.2);db.row_factory=sqlite3.Row
    try:
        if not apply:db.execute('PRAGMA query_only=ON')
        articles=[r[0] for r in db.execute('SELECT article_key FROM live_articles INDEXED BY live_article_observed '
                   'WHERE first_seen_at>=? AND first_seen_at<? ORDER BY first_seen_at LIMIT 129',(since,until))]
        if len(articles)>128:raise ValueError('Use a smaller recent time window')
        targets=[]
        for key in articles:
            targets.extend((key,r[0]) for r in db.execute('SELECT ticker FROM live_deliveries WHERE article_key=? '
                  'AND processing_started_at IS NOT NULL AND (raw_id IS NOT NULL OR standard_id IS NOT NULL)',(key,)))
        if len(targets)>128:raise ValueError('Use a smaller recent time window')
        if apply:
            db.execute('BEGIN IMMEDIATE')
            for key,ticker in targets:
                # Re-read while owning the source writer so a newer material
                # or target transition cannot be followed by an old snapshot.
                row=db.execute('SELECT * FROM live_deliveries WHERE article_key=? AND ticker=?',(key,ticker)).fetchone()
                if not row or not row['processing_started_at'] or not (row['raw_id'] or row['standard_id']):continue
                receipt=db.execute('INSERT INTO v2_source_receipts(payload) VALUES(?)',
                           (json.dumps(dict(row),ensure_ascii=False,separators=(',',':')),)).lastrowid
                db.execute('INSERT INTO v2_source_outbox(table_name,entity_id,operation,receipt_id,recorded_at) '
                           "VALUES('live_deliveries',?,'BACKFILL',?,?)",
                           (json.dumps([key,ticker],separators=(',',':')),receipt,datetime.now(timezone.utc).isoformat()))
            db.commit()
        return {'articles':len(articles),'targets':len(targets),'applied':apply,'stream_replayed':False,'checkpoint_reset':False}
    finally:
        db.close()

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('database');p.add_argument('since');p.add_argument('until');p.add_argument('--apply',action='store_true')
    a=p.parse_args();print(json.dumps(replay(a.database,a.since,a.until,apply=a.apply)))
