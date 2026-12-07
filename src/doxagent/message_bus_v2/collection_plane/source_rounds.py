"""Rolling-24h source rounds. OR within alternative paths; AND across complements.

No writes or historical fallback; existing plans and covering-index receipts.
"""
import math
from datetime import UTC, datetime


def stamp(value):
    return datetime.fromisoformat(value).timestamp() if value else None


def instant(value):
    return datetime.fromtimestamp(value, UTC).isoformat().replace('+00:00', 'Z')


def evaluate_rounds(plans, receipts, *, interval, until, limit=20, since=None):
    """Receipts are actual due opportunities, not just successful result rows."""
    if not plans:
        return {'expected': 0, 'succeeded': 0, 'ratio': None, 'refresh_seconds': None,
                'from_at': None, 'until_at': None, 'samples': 0}
    interval = max(1, interval)
    # Fully closed logical source slots, aligned in UTC. Unit phases remain real.
    end = math.floor(until / interval) * interval
    begin = max(end - (limit + 1) * interval,
                math.ceil(max(p['epoch'] for p in plans) / interval) * interval)
    proven = {}
    for receipt in receipts:
        if receipt['validated'] and receipt.get('received'):
            key = receipt['unit'], round(receipt['due'], 3)
            proven[key] = min(proven.get(key, receipt['received']), receipt['received'])
    if since is not None:
        begin = max(begin, math.ceil(since / interval)*interval)
    rounds = []
    for start in range(int(begin), int(end), interval):
        groups = {}
        for plan in plans:
            period, epoch = plan['interval'], plan['epoch']
            first = max(0, math.ceil((start - epoch) / period))
            last = math.ceil((start + interval - epoch) / period)
            due = [epoch + n * period for n in range(first, last)]
            if not due:
                continue
            times = [proven.get((plan['unit'], round(at, 3))) for at in due]
            completed = max(times) if all(at is not None for at in times) else None
            groups.setdefault(plan.get('group') or plan['unit'], []).append(completed)
        if not groups:
            continue
        winners = [min(t for t in times if t is not None)
                   if any(t is not None for t in times) else None for times in groups.values()]
        rounds.append((start, max(winners) if all(t is not None for t in winners) else None))
    selected = rounds[-limit:]
    fresh = sorted(at for _, at in rounds if at is not None)
    success = sum(at is not None for _, at in selected)
    return _summary(len(selected),success,fresh,selected[0][0] if selected else None,end)


def _summary(expected, succeeded, fresh, start, end):
    gaps = [b-a for a,b in zip(fresh, fresh[1:]) if b >= a]
    return {'expected': expected, 'succeeded': succeeded,
            'ratio': succeeded / expected if expected else None,
            'refresh_seconds': sum(gaps) / len(gaps) if gaps else None,
            'from_at': instant(start) if start is not None else None,
            'until_at': instant(end) if expected else None, 'samples': len(gaps)}


def recent_rounds_many(store, bindings, now, *, units=None, db=None):
    """Batch heads, then bounded indexed seeks per real unit (never per-message)."""
    if store is None:
        return {}
    return store.hour_summary(bindings, now)


def recent_rounds(store, ticker, bindings, now):
    return recent_rounds_many(store, bindings, now)
