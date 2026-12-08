"""One-shot nullable clocks + existing CDC refresh; run with Bus/BODY fenced."""
from pathlib import Path
import sqlite3

CLOCKS={
    'live_articles':{'initial_task_at':'TEXT','initial_fetch_at':'TEXT',
                     'processing_started_at':'TEXT','processing_input_revision':'INTEGER'},
    'live_deliveries':{'processing_started_at':'TEXT','processing_input_revision':'INTEGER'},
}


def install(path, *, apply=False):
    path=Path(path).resolve()
    with sqlite3.connect(path.as_uri()+'?mode='+('rw' if apply else 'ro'),uri=True,timeout=1) as db:
        missing={}
        for table,fields in CLOCKS.items():
            present={r[1] for r in db.execute('PRAGMA table_info('+table+')')}
            if not present:
                raise ValueError('expected live schema: '+table)
            missing[table]={k:v for k,v in fields.items() if k not in present}
        if apply:
            db.execute('BEGIN IMMEDIATE')
            for table,fields in missing.items():
                for name,kind in fields.items():
                    db.execute('ALTER TABLE '+table+' ADD COLUMN '+name+' '+kind)
    if apply:
        from doxagent.v2_read.outbox import SourceOutbox
        # Use the complete current capture set: a two-table override would
        # incorrectly replace capture_meta.tables_json for other consumers.
        SourceOutbox(path,'bus').migrate()
    return {'missing_before':missing,'applied':bool(apply),'history_backfill':False}


def main():
    import argparse,json
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('database')
    parser.add_argument('--apply',action='store_true')
    args=parser.parse_args()
    print(json.dumps(install(args.database,apply=args.apply)))


if __name__=='__main__':
    main()
