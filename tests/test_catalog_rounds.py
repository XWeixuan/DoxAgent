import json
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from doxagent.api_v2.catalog_rounds import catalog_rounds
from doxagent.message_bus_v2.collection_plane.source_rounds import recent_rounds_many
from doxagent.message_bus_v2.collection_plane.store import AcquisitionStore
from doxagent.v2_read.query_budget import QueryDeadlineExceeded, deadline


def test_partitioned_round_proofs_equal_serial_including_missing_and_retried_work(tmp_path):
    store = AcquisitionStore(tmp_path / 'acquisition.db', initialize=True)
    now = datetime(2026, 12, 4, 15, tzinfo=UTC)
    epoch = now - timedelta(minutes=6)
    bindings = [dict(binding_id=str(i), version=1, polling=dict(target_interval_seconds=60)) for i in range(80)]
    units = []
    with store.connect(write=True) as db:
        for binding in bindings:
            for unit, group in [('a', 'alternative'), ('b', 'alternative'), ('c', 'required')]:
                units.append(dict(binding_id=binding['binding_id'], unit=unit, required=1,
                                  head_json=json.dumps(dict(coverage_plan=dict(epoch=epoch.isoformat(), interval=60, group=group, binding_version=1))),
                                  epoch=epoch.isoformat(), period=60))
                for n in range(6):
                    if (n == 2 and unit == 'c') or (n == 3 and unit == 'a'):
                        continue
                    due = epoch + timedelta(minutes=n)
                    for retry in range(2):
                        db.execute('INSERT INTO cycles(run_id,binding_id,unit,due_at,dispatch_at,status,data_json) VALUES(?,?,?,?,?,?,?)',
                                   (f'{binding["binding_id"]}:{unit}:{n}:{retry}', binding['binding_id'], unit,
                                    due.isoformat(), due.isoformat(), 'CAPTURED',
                                    json.dumps(dict(listing_received_at=(due + timedelta(seconds=retry+1)).isoformat()))))
    with store.connect() as db:
        expected = recent_rounds_many(store, bindings, now, units=units, db=db)
        assert catalog_rounds(store, bindings, now, units=units, db=db) == expected
        assert all(v['expected'] == 6 and v['succeeded'] == 5 for v in expected.values())
        assert catalog_rounds(store, bindings[:2], now, units=units, db=db) == {k: expected[k] for k in ['0', '1']}


def test_parallel_rounds_use_parent_deadline_and_do_not_return_partial(monkeypatch):
    class Store:
        def connect(self):
            return Connection()

    class Connection:
        def __enter__(self):return self
        def __exit__(self, *args):pass
        def set_progress_handler(self, handler, count):self.handler = handler

    def blocked(store, bindings, now, *, db, units):
        assert db.handler() == 1
        error = sqlite3.OperationalError('interrupted')
        error.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
        raise error

    monkeypatch.setattr('doxagent.api_v2.catalog_rounds.recent_rounds_many', blocked)
    token = deadline.set(0)
    try:
        with pytest.raises(QueryDeadlineExceeded):
            catalog_rounds(Store(), [dict(binding_id=str(i)) for i in range(64)], datetime.now(UTC), units=[], db=None)
    finally:
        deadline.reset(token)
