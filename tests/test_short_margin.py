import asyncio
import json
from decimal import Decimal as D

import pytest

from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.planning import TradingConfig
from doxagent.trade_execution.portfolio import validated_margin_change
from tests.test_trade_execution import run_job
from tests.test_trade_execution_shared_equity import setup_shared
from tests.test_trade_groups_capital import open_trade


def setup(path, change=2400):
    clock, repo, rev, ex, b = setup_shared(path)
    CapitalLedger(repo).allocate("DU_TEST", "4000", "fund", "test")
    b.prices.update(MU=D(100), BE=D(50))
    b.available = D(2000)
    b.margin_change = D(change)
    return clock, repo, rev, ex, b


@pytest.mark.parametrize("ratio", ["1", "2"])
def test_reduce_before_funds_and_submit(tmp_path, ratio):
    clock, repo, rev, ex, b = setup(tmp_path)
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(ratio), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "a", cfg, direction="SHORT")
    asyncio.run(run_job(ex, repo, clock, "a:entry"))
    assert [p["quantity"] for p in b.previews] == [15]
    assert [p["quantity"] for p in b.sent] == [7]
    saved, = repo.attempts("a:entry")
    assert saved["quantity"] == 7 and saved["order_id"] == b.sent[0]["order_id"]
    g = repo.require("executions", "a")
    expected = D("702.10") if ratio == "2" else D(702)
    assert D(g["budget_usd"]) == D(g["grant_budget_usd"]) == expected
    assert D(g["plan"]["main_cap"]) == 700
    assert g["plan"]["hedge_quantity"] == 14 * int(ratio)
    assert D(g["hedge_hard_cap_usd"]) == 2250
    with repo.transaction(write=False) as db:
        event = json.loads(db.execute(
            "SELECT payload FROM te_events WHERE kind='margin_decision'").fetchone()[0])
    assert D(event["margin_used"]) == 1120 and D(event["available_after"]) == 880
    b.margin_change = D(0)
    asyncio.run(run_job(ex, repo, clock, "a:hedge:entry"))
    assert len(b.previews) == len(b.sent) == 2
    assert b.sent[1]["quantity"] == 14 * int(ratio)


@pytest.mark.parametrize("change,qty", [("2000", 15), ("2000.01", 7), ("0", 15), ("-1", 15)])
def test_threshold(tmp_path, change, qty):
    clock, repo, rev, ex, b = setup(tmp_path, change)
    b.available = D(6000)
    open_trade(repo, rev, "MU", "a", direction="SHORT")
    asyncio.run(ex.step("a:entry"))
    assert b.sent[0]["quantity"] == qty
    assert len(b.previews) == 1


@pytest.mark.parametrize("value", [None, "", "bad", "NaN", "Infinity", "1.7976931348623157E308"])
def test_invalid(value):
    with pytest.raises(ValueError, match="MARGIN_CHECK_UNAVAILABLE"):
        validated_margin_change(dict(status="VALIDATED", rows=[dict(initial_margin_change=value)]))


def test_config_pin_and_retry(tmp_path):
    clock, repo, rev, ex, b = setup(tmp_path)
    ledger = CapitalLedger(repo)
    ledger.set_short_margin_limit("DU_TEST", "2100", "600", "test")
    ledger.set_ticker_limit("DU_TEST", 3, "test")
    open_trade(repo, rev, "MU", "a", direction="SHORT")
    ledger.set_short_margin_limit("DU_TEST", "5000", "800", "test")
    b.mode = "unfilled"
    asyncio.run(ex.step("a:entry"))
    assert b.sent[0]["quantity"] == 6
    b.mode = "fill"
    b.margin_change = D(100)
    clock.advance()
    asyncio.run(run_job(ex, repo, clock, "a:entry"))
    assert [p["quantity"] for p in b.previews] == [15, 6]
    assert [p["quantity"] for p in b.sent] == [6, 6]


@pytest.mark.parametrize("price,change,reason", [
    (100, 3000, "INSUFFICIENT_MARGIN"), (800, 2400, "BELOW_ONE_SHARE")])
def test_failed_resize(tmp_path, price, change, reason):
    clock, repo, rev, ex, b = setup(tmp_path, change)
    b.prices["MU"] = D(price)
    open_trade(repo, rev, "MU", "a", direction="SHORT")
    asyncio.run(ex.step("a:entry"))
    assert not b.sent and len(b.previews) == 1
    assert repo.attempts("a:entry")[0]["state"] == "NOT_SENT"
    assert repo.require("jobs", "a:entry")["reason"] == reason


@pytest.mark.parametrize("filled,change,expected", [(3, 2400, 7), (3, 5000, 3), (8, 2400, 8)])
def test_partial_before_first_trigger(tmp_path, filled, change, expected):
    from tests.test_v3_admission_recovery import emit_fill

    clock, repo, rev, ex, b = setup(tmp_path, 500)
    cfg = TradingConfig(hedge_enabled=True, margin_index_etf="BE")
    open_trade(repo, rev, "MU", "a", cfg, direction="SHORT")
    b.mode = "unfilled"
    asyncio.run(ex.step("a:entry"))
    a = b.sent[0]
    b.positions[a["contract"]["con_id"]] = -filled
    emit_fill(b, a, clock, filled)
    b.sink("order", dict(order_id=a["order_id"], client_id=a["client_id"],
                         order_ref=a["order_ref"], status="Cancelled", filled=str(filled)))
    b.margin_change = D(change)
    b.mode = "fill"
    asyncio.run(run_job(ex, repo, clock, "a:entry"))
    assert [p["quantity"] for p in b.previews] == [15, 15 - filled]
    assert [p["quantity"] for p in b.sent[1:]] == ([4] if expected == 7 else [])
    g = repo.require("executions", "a")
    assert g["filled_qty"] == g["plan"]["main_quantity"] == expected
    assert D(g["budget_usd"]) == max(700, filled * 100) + 2
    b.margin_change = D(0)
    asyncio.run(run_job(ex, repo, clock, "a:hedge:entry"))
    assert b.sent[-1]["quantity"] == 2 * expected


@pytest.mark.parametrize("before_commit", [True, False])
def test_crash_boundary(tmp_path, monkeypatch, before_commit):
    from tests.test_v3_admission_recovery import Crash, restart

    clock, repo, rev, ex, b = setup(tmp_path)
    open_trade(repo, rev, "MU", "a", direction="SHORT")

    def crash(*args, **kwargs):
        raise Crash

    original = repo._event_in

    def interrupt(db, account, kind, value):
        if kind == "margin_decision":
            raise Crash
        original(db, account, kind, value)

    if before_commit:
        monkeypatch.setattr(repo, "_event_in", interrupt)
    else:
        monkeypatch.setattr(repo, "mark_submitting", crash)
    with pytest.raises(Crash):
        asyncio.run(ex.step("a:entry"))
    assert not b.sent
    assert repo.attempts("a:entry")[0]["quantity"] == (15 if before_commit else 7)
    repo, ex = restart(repo, b)
    if not before_commit:
        b.margin_change = D(100)
    asyncio.run(run_job(ex, repo, clock, "a:entry"))
    assert [p["quantity"] for p in b.sent] == [7]


def test_no_small_integer_pair(tmp_path):
    clock, repo, rev, ex, b = setup(tmp_path)
    b.prices["BE"] = D(1000)
    cfg = TradingConfig(hedge_enabled=True, margin_index_etf="BE")
    open_trade(repo, rev, "MU", "a", cfg, direction="SHORT")
    asyncio.run(ex.step("a:entry"))
    assert len(b.previews) == 1 and not b.sent
    assert repo.require("jobs", "a:entry")["reason"] == "NO_VALID_INTEGER_COMBINATION"


def test_high_preview_explicit_denial(tmp_path):
    clock, repo, rev, ex, b = setup(tmp_path)
    preview = b.what_if

    def deny(*args, **kwargs):
        result = preview(*args, **kwargs)
        result["rows"][0]["warning"] = "Insufficient funds"
        return result

    b.what_if = deny
    open_trade(repo, rev, "MU", "a", direction="SHORT")
    asyncio.run(ex.step("a:entry"))
    assert len(b.previews) == 1 and not b.sent
    assert repo.require("jobs", "a:entry")["reason"] == "INSUFFICIENT_MARGIN"
