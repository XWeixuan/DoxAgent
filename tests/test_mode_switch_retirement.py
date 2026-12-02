import json
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from doxagent.v2_control.repository import ControlError
from doxagent.v2_control.running_mode_switch import retire_policy_feedback, switch_fence


def test_policy_retirement_is_bounded_audit_and_keeps_original_rows():
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE runtime_values(namespace,key,payload,PRIMARY KEY(namespace,key))")
    db.execute("CREATE TABLE runtime_v2_cases(case_id,ticker,payload_json)")
    db.execute("INSERT INTO runtime_v2_cases VALUES('case','MU','{}')")
    for table in ('runtime_v2_trade_records','runtime_v2_badcases','runtime_v2_w3_coverage_gaps'):
        db.execute(f"CREATE TABLE {table}(case_id,daily_status)")
        db.execute(f"INSERT INTO {table} VALUES('case','PENDING')")
    journal = SimpleNamespace(clock=lambda: datetime(2026,12,3,tzinfo=UTC))
    operation = dict(id="op",ticker="MU")
    retire_policy_feedback(journal,db,operation,dict(revision_id="full"))
    original = db.execute("SELECT payload FROM runtime_values").fetchone()[0]
    audit = json.loads(original)
    assert audit['operation_id']=='op' and audit['source_revision']=='full'
    assert audit['tables']['runtime_v2_trade_records']==dict(highwater=1,count=1)
    db.execute("INSERT INTO runtime_v2_trade_records VALUES('case','PENDING')")
    retire_policy_feedback(journal,db,operation,dict(revision_id="full"))
    assert db.execute("SELECT payload FROM runtime_values").fetchone()[0] == original
    assert db.execute("SELECT count(*) FROM runtime_v2_trade_records WHERE daily_status='PENDING'").fetchone()[0]==2
    assert audit['tables']['runtime_v2_trade_records']['highwater'] < db.execute("SELECT max(rowid) FROM runtime_v2_trade_records").fetchone()[0]


def test_terminal_or_superseded_switch_cannot_commit():
    db=sqlite3.connect(":memory:")
    db.execute("CREATE TABLE v2_operations(id,ticker,state,payload)")
    db.execute("CREATE TABLE v2_ticker_control(ticker,payload)")
    operation=dict(epoch=2,kind='RESTART',body=dict(running_mode='LIGHTWEIGHT'))
    db.execute("INSERT INTO v2_operations VALUES('op','MU','RUNNING',?)",(json.dumps(operation),))
    db.execute("INSERT INTO v2_ticker_control VALUES('MU',?)",(json.dumps(dict(epoch=2,analysis_allowed=False)),))
    switch_fence(db,'MU','op',2)
    db.execute("UPDATE v2_operations SET state='FAILED'")
    with pytest.raises(ControlError,match='OPERATION_SUPERSEDED'):
        switch_fence(db,'MU','op',2)
    db.execute("UPDATE v2_operations SET state='RUNNING'")
    with pytest.raises(ControlError,match='OPERATION_SUPERSEDED'):
        switch_fence(db,'MU','op',3)
