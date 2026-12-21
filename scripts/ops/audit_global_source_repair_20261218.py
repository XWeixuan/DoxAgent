"""Read-only acceptance for the production collector_work/collector_plan schema."""
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

ROOT = Path('/data/bus')


def main():
    bus = sqlite3.connect((ROOT/'bus.sqlite3').as_uri()+'?mode=ro', uri=True, timeout=2)
    sources = {sid: json.loads(raw) for sid, raw in bus.execute('select source_id,data_json from source_definitions')}
    bindings = {bid: json.loads(raw) for bid, raw in bus.execute('select binding_id,data_json from ticker_source_bindings where tombstoned_at is null')}
    bus.close()
    # Use the owning reducer: old physical work rows can still retain historical
    # membership. Counting them directly overstates live failed subscriptions.
    from doxagent.message_bus_v2.collection_plane.observability import binding_states
    heads = binding_states() or {}
    summary = {}
    for bid, h in heads.items():
        binding = bindings.get(bid, {})
        sid = binding.get('source_id')
        if not binding.get('enabled') or not binding.get('polling', {}).get('enabled') or not sources.get(sid, {}).get('enabled') or not h.get('collection_active'):
            continue
        row = summary.setdefault(sid, {'active_bindings':0, 'succeeded':0, 'errors':{}, 'bindings':set(), 'latency_ms':[], 'details':[]})
        row['active_bindings'] += 1
        row['bindings'].add(bid)
        row['succeeded'] += h.get('status') == 'succeeded' and not h.get('last_error_code')
        if h.get('last_latency_ms') is not None:
            row['latency_ms'].append(h['last_latency_ms'])
        if h.get('last_error_code'):
            code = h['last_error_code']
            row['errors'][code] = row['errors'].get(code, 0) + 1
        row['details'].append({'binding_id':bid, 'status':h.get('status'), 'error':h.get('last_error_code'), 'message':h.get('last_error_message'), 'attempt':h.get('last_dispatch_at'), 'capture':h.get('last_capture_at'), 'success':h.get('last_success_at'), 'latency_ms':h.get('last_latency_ms')})
    for row in summary.values():
        row['bindings'] = sorted(row['bindings'])
        values = row.pop('latency_ms')
        row['latency_median_ms'] = median(values) if values else None
    print(json.dumps({'at':datetime.now(UTC).isoformat(), 'basis':'OWNER_BINDING_REDUCER', 'sources':summary}, ensure_ascii=False))


if __name__ == '__main__':
    main()
