"""Fast physical units must retain logical-source coverage and completion clocks."""
import json
import random
from datetime import UTC, datetime

import pytest

from doxagent.message_bus_v2.collection_plane.source_rounds import (
    _compact_subrounds, evaluate_rounds, recent_rounds_many,
)
from doxagent.message_bus_v2.collection_plane.store import AcquisitionStore


@pytest.mark.parametrize('periods', [(1,), (2,), (1, 2, 5), (2, 5, 10)])
@pytest.mark.parametrize('retry', [False, True])
def test_subround_sql_matches_exact_reference_with_races_complements_and_retries(tmp_path, periods, retry):
    base = datetime(2026, 11, 20, tzinfo=UTC).timestamp()
    phases = [.9996, 5.5, 11.123456]
    plans = [dict(unit=str(i), group='race' if i < 2 else 'required',
                  epoch=base+phases[i], interval=period)
             for i, period in enumerate(periods)]
    until = base+80*20+7
    now = datetime.fromtimestamp(until, UTC)
    store = AcquisitionStore(tmp_path/'acq.db', initialize=True)
    rng = random.Random(531)
    receipts, records = [], []
    for plan in plans:
        for n in range(int((until-plan['epoch'])/plan['interval'])+1):
            if rng.random() < .025:
                continue
            due = plan['epoch']+n*plan['interval']
            for delay in ([1.5, 7.5] if retry else [1.5]):
                received = due+delay
                receipts.append(dict(unit=plan['unit'], due=due, received=received, validated=True))
                records.append((str(len(records)), 'binding', plan['unit'],
                    datetime.fromtimestamp(due, UTC).isoformat(),
                    datetime.fromtimestamp(due, UTC).isoformat(), 'CAPTURED',
                    json.dumps(dict(listing_received_at=datetime.fromtimestamp(received, UTC).isoformat()))))
        # A successful receipt from a different phase is not evidence of the
        # current plan's due opportunity, even within the same source slot.
        wrong = plan['epoch']+20+.125
        records.append((str(len(records)), 'binding', plan['unit'],
                        datetime.fromtimestamp(wrong, UTC).isoformat(),
                        datetime.fromtimestamp(wrong, UTC).isoformat(), 'CAPTURED',
                        json.dumps(dict(listing_received_at=datetime.fromtimestamp(wrong+1, UTC).isoformat()))))
    with store.connect(write=True) as db:
        db.executemany('INSERT INTO cycles(run_id,binding_id,unit,due_at,dispatch_at,status,data_json) VALUES(?,?,?,?,?,?,?)', records)
    reference = evaluate_rounds(plans, receipts, interval=20, until=until, limit=4320, since=until-86400)
    with store.connect() as db:
        result = _compact_subrounds(db, 'binding', plans, 20, now, until)
    for key in ['expected', 'succeeded', 'ratio', 'from_at', 'until_at', 'samples']:
        assert result[key] == reference[key], key
    assert result['refresh_seconds'] == pytest.approx(reference['refresh_seconds'], abs=1e-6)


def test_recent_rounds_reduces_fast_units_in_sql_without_materializing_receipts(tmp_path):
    store = AcquisitionStore(tmp_path/'acq.db', initialize=True)
    now = datetime(2026, 11, 20, 0, 5, tzinfo=UTC)
    epoch = now.timestamp()-300
    units = [dict(binding_id='binding', unit='IR:news', required=1, epoch=None, period=1,
                  head_json=json.dumps(dict(coverage_plan=dict(epoch=datetime.fromtimestamp(epoch, UTC).isoformat(),
                    interval=1, binding_version=1, group=None))))]
    binding = dict(binding_id='binding', version=1, polling=dict(target_interval_seconds=20))
    statements = []
    with store.connect() as db:
        db.set_trace_callback(statements.append)
        result = recent_rounds_many(store, [binding], now, units=units, db=db)['binding']
    assert result['expected'] == 15 and result['succeeded'] == 0
    assert len(statements) == 1
    assert 'round_proof' in statements[0] and 'cycles_unit_time' in statements[0]
