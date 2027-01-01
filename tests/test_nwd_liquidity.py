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
    fixture(tmp_path)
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
    r._tables = tuple((s, e, now + timedelta(hours=1), v) for s, e, _, v in r._tables)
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
