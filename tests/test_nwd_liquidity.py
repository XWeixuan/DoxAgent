from datetime import UTC, datetime, timedelta

import pytest

from doxagent.nwd.liquidity import LiquidityReader, features
from doxagent.nwd.liquidity_batch import build, publish, sessions
from doxagent.nwd.liquidity_collect import atomic

MONDAY = datetime(2027, 1, 4).date()


def bars(price=".10", low=15):
    return [
        dict(date=d.replace("-", ""), close=price, wap=1, volume=99999 if i < low else 100000)
        for i, d in enumerate(sessions(MONDAY))
    ]


@pytest.mark.parametrize(
    "price,low,status,reasons",
    [
        (".10", 15, "BLOCK", ["A", "B"]),
        (".10", 14, "BLOCK", ["A"]),
        (".10001", 15, "BLOCK", ["B"]),
        (".10001", 14, "PASS", []),
        (".9999", 15, "BLOCK", ["B"]),
        ("1", 20, "PASS", []),
    ],
)
def test_boundaries(price, low, status, reasons):
    assert features(bars(price, low), sessions(MONDAY))["status"] == status
    assert features(bars(price, low), sessions(MONDAY))["reasons"] == reasons


def test_missing_and_invalid_are_not_zero():
    ds = sessions(MONDAY)
    assert features(bars(".5")[:-1], ds)["status"] == "UNKNOWN"
    assert features(bars(".5")[1:], ds)["status"] == "UNKNOWN"
    assert features(bars("1")[1:], ds)["status"] == "PASS"
    assert features(bars(".1")[1:], ds)["status"] == "BLOCK"
    b = bars(".5")
    b[0]["wap"] = "nan"
    assert features(b, ds)["status"] == "UNKNOWN"
    with pytest.raises(ValueError, match="DUPLICATE"):
        features(b + b[:1], ds)


def fixture(root, price=".05", monday=MONDAY):
    import hashlib

    universe = dict(
        version="u1", securities=[dict(symbol=v, exchange="NASDAQ") for v in ("AAPL", "MSFT")]
    )
    run = root / "run"
    data = dict(contract=dict(con_id=1), response=dict(bars=bars(price)))
    atomic(run / "receipts" / (hashlib.sha256(b"AAPL").hexdigest()[:24] + ".json"), data)
    atomic(
        run / "receipts" / (hashlib.sha256(b"MSFT").hexdigest()[:24] + ".json"),
        dict(contract=dict(con_id=2), response=dict(bars=bars("2"))),
    )
    d = build(root, run, universe, monday, built_at=datetime(2027, 1, 2, tzinfo=UTC))
    publish(root, d)
    return d


def test_weekly_switch_corruption_and_expiry(tmp_path):
    snapshot = fixture(tmp_path)
    assert len(snapshot["rows"]["AAPL"]["dollars20"]) == 20
    assert b"dollars20" not in next((tmp_path / "versions").glob("*.tsv")).read_bytes()
    r = LiquidityReader(tmp_path, "u1")
    r.reload()
    before = datetime(2027, 1, 4, 4, 59, tzinfo=UTC)
    after = before + timedelta(minutes=1)
    assert r.lookup("AAPL", before, before)["status"] == "UNKNOWN"
    assert r.lookup("AAPL", after, after)["status"] == "BLOCK"
    assert r.lookup("AAPL", after, after, universe="other")["status"] == "UNKNOWN"
    assert set(r.lookup("AAPL", after, after, full=False)) < set(r.lookup("AAPL", after, after))
    later = after + timedelta(days=7)
    assert r.lookup("AAPL", later, later)["source_status"] == "STALE"
    end = after + timedelta(days=14)
    assert r.lookup("AAPL", end, end)["status"] == "UNKNOWN"
    atomic(tmp_path / "index.json", dict(versions=[dict(file="../bad", sha256="bad")]))
    with pytest.raises(ValueError):
        r.reload()
    assert r.lookup("AAPL", after, after)["status"] == "BLOCK"


def test_no_midweek_future_or_historical_rewrite(tmp_path):
    fixture(tmp_path)
    r = LiquidityReader(tmp_path, "u1")
    r.reload()
    now = datetime(2027, 1, 5, tzinfo=UTC)
    assert r.lookup("AAPL", now - timedelta(days=8), now)["status"] == "UNKNOWN"
    r._tables = tuple(
        (s, e, now + timedelta(hours=1), v, a, rows) for s, e, _, v, a, rows in r._tables
    )
    assert r.lookup("AAPL", now, now)["status"] == "UNKNOWN"


def test_pending_recovery_and_ack(tmp_path):
    from doxagent.nwd.repository import NwdRepository
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal

    j = RuntimeJournal(tmp_path / "runtime.db")
    # Simulate legacy history written by the pre-upgrade service.
    for key, value in [
        ("old", dict(status="NO_TRADE")),
        ("ack", dict(status="NO_TRADE", ack_pending=True)),
        ("active", dict(status="W3_RUNNING")),
    ]:
        j.set("nwd_cases", key, value)
    r = NwdRepository(j)
    assert r.pending() == ["ack", "active"]
    r.acknowledge("ack")
    assert r.pending() == ["active"]
    with j.transaction(expand=False) as db:
        r.put(db, "nwd_cases", "active", dict(status="NO_TRADE"))
    assert NwdRepository(j).pending() == []


def test_batch_failures_and_collision(tmp_path):
    import hashlib

    u = dict(version="u", securities=[dict(symbol=s) for s in ("AAPL", "FAIL", "MSFT")])
    run = tmp_path / "run"
    for s in ("AAPL", "FAIL", "MSFT"):
        atomic(
            run / "receipts" / (hashlib.sha256(s.encode()).hexdigest()[:24] + ".json"),
            dict(contract=dict(con_id=2 if s == "MSFT" else 1), response=dict(bars=bars("2"))),
        )
    result = build(tmp_path, run, u, MONDAY)
    assert result["rows"]["AAPL"]["status"] == result["rows"]["FAIL"]["status"] == "UNKNOWN"


def test_intent_evidence_is_durable_without_rewriting_raw_decision(tmp_path):
    from doxagent.message_bus_v2.schema import RawMessageInput
    from doxagent.nwd.repository import NwdRepository
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal

    r = NwdRepository(RuntimeJournal(tmp_path / "r.db"))
    cfg = r.configure({"enabled": True}, 0)
    identity = r.accept(
        RawMessageInput(raw_payload={}, title="test", url="https://example.test"),
        "test",
        [],
        {},
        "key",
        cfg.epoch,
    )
    c = r.detail(identity)
    r.transition(c["case_id"], "W3_PENDING", target_ticker="AAPL")
    evidence = dict(status="BLOCK", reasons=["A"], version="v")
    decision = dict(decision="SHORT", reason="original")
    r.transition(c["case_id"], "INTENT_RECORDED", w3_result=decision, liquidity=evidence)
    value = r.journal.get("nwd_intents", c["case_id"])
    assert value["decision"] == decision
    assert value["liquidity"] == evidence
    assert value["mode"] == "INTENTS_ONLY"


def test_partial_table_rejected(tmp_path):
    fixture(tmp_path)
    r = LiquidityReader(tmp_path, "u1", symbols=["AAPL", "MSFT", "MISSING"])
    with pytest.raises(ValueError, match="COVERAGE"):
        r.reload()


def test_inherited_evidence_never_extends_its_expiry(tmp_path):
    fixture(tmp_path)
    r = LiquidityReader(tmp_path, "u1")
    r.reload()
    start, end, built, version, asof, rows = r._tables[0]
    import json
    from types import MappingProxyType

    row = dict(json.loads(rows["AAPL"]), expires_at="2027-01-11T00:00:00-05:00")
    r._tables = (
        (start, end, built, version, asof, MappingProxyType({"AAPL": json.dumps(row).encode()})),
    )
    n = datetime(2027, 1, 11, 5, tzinfo=UTC)
    assert r.lookup("AAPL", n, n)["reasons"] == ["EVIDENCE_EXPIRED"]


def test_reader_accepts_calendar_weeks_across_fall_dst(tmp_path):
    import hashlib

    from doxagent.nwd.liquidity_batch import write_runtime

    # Fourteen local dates span 337 hours at the November DST change.
    d = dict(
        rule="nwd-liquidity-ab-v1",
        universe="u",
        version="dst",
        days=sessions(datetime(2026, 10, 26).date()),
        built_at="2026-10-24T12:00:00+00:00",
        effective_from="2026-10-26T00:00:00-04:00",
        valid_until="2026-11-09T00:00:00-05:00",
        rows={"AAPL": dict(status="PASS", reasons=[])},
    )
    p = tmp_path / "versions/dst.tsv"
    write_runtime(p, d)
    atomic(
        tmp_path / "index.json",
        dict(versions=[dict(file=p.name, sha256=hashlib.sha256(p.read_bytes()).hexdigest())]),
    )
    r = LiquidityReader(tmp_path, "u")
    r.reload()
    n = datetime(2026, 11, 8, 12, tzinfo=UTC)
    assert r.lookup("AAPL", n, n)["status"] == "PASS"


@pytest.mark.parametrize("direction", ["LONG", "SHORT", "NO_TRADE"])
async def test_w3_completion_uses_small_evidence_and_keeps_raw_result(tmp_path, direction):
    from types import SimpleNamespace

    from doxagent.message_bus_v2.schema import RawMessageInput
    from doxagent.nwd.liquidity import compact
    from doxagent.nwd.repository import NwdRepository
    from doxagent.nwd.service import NwdService
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal

    r = NwdRepository(RuntimeJournal(tmp_path / "runtime.db"))
    cfg = r.configure({"enabled": True}, 0)
    now = datetime.now(UTC)
    key = r.accept(
        RawMessageInput(raw_payload={}, title="test", url="https://example.test"),
        "test",
        [],
        dict(lower=now.isoformat(), upper=now.isoformat(), precision="second", evidence="original"),
        "key",
        cfg.epoch,
    )
    r.transition(key, "W3_PENDING", target_ticker="AAPL")
    decision = dict(decision=direction, reason="raw")
    calls = []

    async def w3(case, dispatch):
        assert await dispatch()
        calls.append(case["case_id"])
        return decision, {}

    class Reader:
        def lookup(self, ticker, publication, now, universe, full):
            return compact(
                dict(
                    status="BLOCK",
                    reasons=["A"],
                    version="v",
                    prev_close=".05",
                    low_days=5,
                    valid_days=20,
                ),
                full,
            )

    service = NwdService(r, None, SimpleNamespace(w3=w3), liquidity=Reader())
    await service.process(r.detail(key))
    actual = r.detail(key)
    assert actual["w3_result"] == decision and calls == [key]
    assert ("prev_close" in actual["liquidity"]) == (direction != "NO_TRADE")
    assert actual["liquidity"]["status"] == "BLOCK"
    assert actual["status"] == ("NO_TRADE" if direction == "NO_TRADE" else "INTENT_RECORDED")


def test_daily_audit_counts_only_completed_w3_and_never_backfills(tmp_path):
    import hashlib
    import json
    import sqlite3

    from doxagent.nwd.liquidity_audit import audit

    db = tmp_path / "runtime.db"
    con = sqlite3.connect(db)
    con.execute("create table runtime_values(namespace text,key text,payload text)")
    for i, status in enumerate(["NO_TRADE", "INTENT_RECORDED", "EXPIRED"]):
        con.execute(
            "insert into runtime_values values('nwd_cases',?,?)",
            (
                str(i),
                json.dumps(
                    dict(
                        status=status,
                        target_ticker="AAPL",
                        publication=dict(lower="2026-12-30T12:00:00+00:00"),
                    )
                ),
            ),
        )
    con.commit()
    con.close()
    run = tmp_path / "run"
    atomic(
        run / "receipts" / (hashlib.sha256(b"AAPL").hexdigest()[:24] + ".json"),
        dict(response=dict(bars=bars(".05"))),
    )
    audit(tmp_path, run, MONDAY, sessions, db)
    d = json.loads((tmp_path / "audit/2027-01-04-daily-comparison.json").read_text())
    assert d["completed_w3"] == 2
    assert all(r["weekly"]["status"] == "NOT_EVALUATED" for r in d["rows"])
    assert all(r["retrospective_daily"]["status"] == "BLOCK" for r in d["rows"])
    con = sqlite3.connect(db)
    assert all(
        "liquidity" not in json.loads(r[0])
        for r in con.execute("select payload from runtime_values")
    )
    con.close()


def test_retention_only_removes_owned_dated_runs(tmp_path):
    from doxagent.nwd.liquidity_batch import prune

    for d in ["2027-01-04", "2027-01-11", "2027-01-18", "2027-01-25", "2027-02-01"]:
        (tmp_path / "runs" / d).mkdir(parents=True)
    foreign = tmp_path / "runs" / "other-business"
    foreign.mkdir()
    (tmp_path / "versions").mkdir()
    atomic(tmp_path / "index.json", dict(versions=[]))
    prune(tmp_path)
    assert foreign.exists()
    assert not (tmp_path / "runs/2027-01-04").exists()
    assert len(list((tmp_path / "runs").iterdir())) == 5


def test_only_daily_permission_notice_waits_for_real_end():
    import threading
    from types import SimpleNamespace

    from doxagent.nwd.liquidity_collect import ended_day_warnings

    event = threading.Event()
    seen = []

    def original(request, *args):
        seen.append(request)
        event.set()

    app = SimpleNamespace(error=original, historical_events={7: event})
    warnings = ended_day_warnings(app)
    app.error(
        7, 2188, "Up-to-the-second historical data requires additional subscription for the API."
    )
    assert len(warnings) == 1 and not event.is_set()
    app.error(7, 162, "No data")
    assert event.is_set() and seen == [7]
    app.error(8, 2188, "Not a historical daily request")
    assert seen == [7, 8]
