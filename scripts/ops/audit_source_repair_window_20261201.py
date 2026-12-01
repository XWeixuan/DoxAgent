"""Bounded, read-only natural-cycle evidence; never invokes a publisher."""
import argparse
from collections import defaultdict
from datetime import datetime, UTC
import json
import math
from pathlib import Path
import sqlite3
import time


def stats(values):
    values = sorted(values)
    return {'n': len(values), 'mean': sum(values)/len(values) if values else None,
            'p95': values[math.ceil(.95*len(values))-1] if values else None}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--since', required=True)
    parser.add_argument('--until', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    end = datetime.fromisoformat(args.until)
    if end > datetime.now(UTC):
        raise ValueError('The requested observation has not finished')
    db = sqlite3.connect('file:/data/bus/acquisition.sqlite3?mode=ro', uri=True)
    db.execute('pragma query_only=ON')
    began = time.monotonic()
    db.set_progress_handler(lambda: int(time.monotonic()-began > 20), 10000)
    result = defaultdict(lambda: {'required_units': 0, 'healthy_units': 0, 'errors_now': [],
                                 'statuses': {}, 'failures': {}, 'physical_operations': 0})
    for sid, bid, unit, raw in db.execute('select source_id,binding_id,unit,head_json from units where required=1'):
        head = json.loads(raw)
        result[sid]['required_units'] += 1
        result[sid]['healthy_units'] += bool(head.get('status') == 'succeeded' and not head.get('last_error_code'))
        if head.get('last_error_code'):
            result[sid]['errors_now'].append({'binding': bid, 'unit': unit, 'code': head['last_error_code'],
                                            'detail': head.get('last_error_message'), 'last_success_at': head.get('last_success_at')})
    for sid, status, reason, n in db.execute("""select source_id,status,reason,count(*) from cycles indexed by cycles_time
        where dispatch_at>=? and dispatch_at<? and status in ('CAPTURED','FAILED','DEFERRED')
        group by source_id,status,reason""", (args.since, args.until)):
        row = result[sid]
        row['statuses'][status] = row['statuses'].get(status, 0)+n
        if status == 'FAILED':
            row['failures'][reason] = row['failures'].get(reason, 0)+n
    for sid, n in db.execute("""select source_id,count(distinct json_extract(data_json,'$.physical_run_id'))
        from cycles indexed by cycles_time where dispatch_at>=? and dispatch_at<?
        and status in ('CAPTURED','FAILED','DEFERRED') group by source_id""", (args.since, args.until)):
        result[sid]['physical_operations'] = n
    receipts = defaultdict(set)
    for sid, bid, unit, at in db.execute("""select source_id,binding_id,unit,json_extract(data_json,'$.listing_received_at')
        from cycles indexed by cycles_time where dispatch_at>=? and dispatch_at<? and status='CAPTURED'
        and json_extract(data_json,'$.list_validated')=1 and json_extract(data_json,'$.required')=1""", (args.since, args.until)):
        if at:
            receipts[(sid, bid, unit)].add(datetime.fromisoformat(at))
    gaps = defaultdict(list)
    for (sid, _, _), values in receipts.items():
        values = sorted(values)
        gaps[sid].extend((b-a).total_seconds() for a, b in zip(values, values[1:]))
    for sid in result:
        result[sid]['refresh_seconds'] = stats(gaps[sid])
    output = {'since': args.since, 'until': args.until, 'snapshot_at': datetime.now(UTC).isoformat(),
              'sources': dict(result)}
    args.output.write_text(json.dumps(output, indent=2))
    print(json.dumps({'sources': len(result), 'failed_now': {sid: len(v['errors_now']) for sid, v in result.items() if v['errors_now']}}))


if __name__ == '__main__':
    main()
