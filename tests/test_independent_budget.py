import asyncio
import json
from decimal import Decimal as D

import pytest

from doxagent.trade_execution import groups
from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.independent_budget import hedge_room, increment, pair
from doxagent.trade_execution.planning import TradingConfig
from tests.test_trade_execution import run_job
from tests.test_trade_execution_shared_equity import setup_shared
from tests.test_trade_groups_capital import open_trade


@pytest.mark.parametrize("ratio", [".2", ".66", "1.5", "2", "10"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_real_executor_independent_main_and_cap(tmp_path, ratio, direction):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    CapitalLedger(repo).allocate("DU_TEST", "4000", "4000", "test")
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(ratio), margin_index_etf="BE")
    b.prices.update(MU=D(200), BE=D(70))
    open_trade(repo, rev, "MU", "v3", cfg, direction=direction)
    for suffix in (":entry", ":hedge:entry"):
        asyncio.run(run_job(ex, repo, clock, "v3" + suffix))
    g = repo.require("executions", "v3")
    assert g["allocation_policy_version"] == 3
    assert D(g["plan"]["main_cap"]) == 2000
    assert len(b.sent) == 2
    assert b.sent[0]["quantity"] in (9, 10)
    assert D(b.sent[1]["quantity"]) * D(b.sent[1]["sizing_price"]) <= 3000
    assert repo.require("jobs", "v3:hedge:entry")["state"] == "DONE"
    with repo.transaction() as db:
        groups.request_exit(db, "v3", clock().isoformat(), "TEST")
    for suffix in (":exit", ":hedge:exit"):
        asyncio.run(run_job(ex, repo, clock, "v3" + suffix))
    assert repo.require("executions", "v3")["group_state"] == "CLOSED"


def test_integer_reference():
    for r in (D(".01"), D(".2"), D(".66"), D("1.5"), D("1.5001"), D(2), D(10)):
        for mp in (D(1), D(3), D(17), D(41)):
            for hp in (D(1), D(9), D(29), D(61)):
                valid = []
                for m in range(1, int(40 // mp) + 1):
                    for h in range(1, int(60 // hp) + 1):
                        M = m * mp
                        H = h * hp
                        if (r * M > 60 and h == int(60 // hp)) or (
                            r * M <= 60 and abs(H - r * M) <= D(".1") * M
                        ):
                            valid.append((m, h))
                if not valid:
                    with pytest.raises(ValueError):
                        pair(D(40), D(60), r, mp, hp)
                else:
                    expected = min(
                        valid, key=lambda x: (-x[0], abs(x[1] * hp - min(60, r * x[0] * mp)), x[1])
                    )
                    p = pair(D(40), D(60), r, mp, hp)
                    assert (p["main_quantity"], p["hedge_quantity"]) == expected


def test_actual_main_not_ratio_clamp_and_partial_remaining():
    assert increment(D(1000), D(2), D(3000), D(50)) == 40
    assert increment(D(1000), D(4), D(3000), D(70)) == 42
    assert increment(D(2000), D(2), D(3000), D(70), D(700)) == 32
    assert increment(D(2000), D(2), D(3000), D(70), D(2990)) == 0


def test_limit_pin_and_setter_merge(tmp_path):
    _, repo, rev, _, _ = setup_shared(tmp_path)
    repo.journal.set("execution_account_limits", "DU_TEST", dict(margin_main_limit_usd="1800"))
    CapitalLedger(repo).set_ticker_limit("DU_TEST", 2, "test")
    open_trade(repo, rev, "MU", "pin")
    assert repo.require("executions", "pin")["main_limit_usd"] == "1800"
    assert repo.require("executions", "pin")["hedge_hard_cap_usd"] == "2700.0"


def test_main_limit_management_validation_and_merge(tmp_path):
    _, repo, _, _, _ = setup_shared(tmp_path)
    ledger = CapitalLedger(repo)
    ledger.set_ticker_limit("DU_TEST", 3, "test")
    value = ledger.set_main_limit("DU_TEST", "1800", "user change")
    assert value["max_concurrent_tickers"] == 3
    assert value["margin_main_limit_usd"] == "1800"
    for amount in ["0", "-1", "NaN", "Infinity"]:
        with pytest.raises(ValueError):
            ledger.set_main_limit("DU_TEST", amount, "invalid")


def test_same_ticker_hedge_reservation_and_legacy_pin(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "first", cfg)
    asyncio.run(run_job(ex, repo, clock, "first:entry"))
    g = repo.require("executions", "first")
    with repo.transaction(write=False) as db:
        assert hedge_room(repo, db, {**g, "id": "another"}) == 0
    # Old version is a durable pin: new admissions do not rewrite existing groups.
    with repo.transaction() as db:
        g["allocation_policy_version"] = 2
        db.execute("UPDATE te_executions SET payload=? WHERE id=?", (json.dumps(g), "first"))
    open_trade(repo, rev, "ONDS", "new")
    assert repo.require("executions", "first")["allocation_policy_version"] == 2


def test_two_cases_share_ticker_cap_without_blocking_other_slot(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    ledger = CapitalLedger(repo)
    ledger.allocate("DU_TEST", "1005", "small", "test")
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    for identity in ["a", "b"]:
        open_trade(repo, rev, "MU", identity, cfg)
        for suffix in [":entry", ":hedge:entry"]:
            asyncio.run(run_job(ex, repo, clock, identity + suffix))
        if identity == "a":
            ledger.allocate("DU_TEST", "4000", "increase", "test")
    with repo.transaction(write=False) as db:
        from doxagent.trade_execution.independent_budget import spent

        values = [spent(repo, db, repo.require("executions", i)) for i in ["a", "b"]]
    assert sum(v["MAIN"] for v in values) <= 2000
    assert sum(v["HEDGE"] for v in values) <= 3000
    assert len(b.sent) == 4


def test_hedge_one_share_can_exceed_strategy_equity(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    CapitalLedger(repo).allocate("DU_TEST", "2005", "fund", "test")
    b.prices.update(MU=D(100), BE=D(2500))
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(4), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "bigETF", cfg, direction="SHORT")
    for suffix in [":entry", ":hedge:entry"]:
        asyncio.run(run_job(ex, repo, clock, "bigETF" + suffix))
    assert len(b.sent) == 2
    assert b.sent[1]["quantity"] == 1


def test_concurrent_groups_account_main_pool_and_ticker_count(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    CapitalLedger(repo).allocate("DU_TEST", "4000", "fund", "test")
    for ticker in ["MU", "BE", "ONDS"]:
        open_trade(repo, rev, ticker, "v3:" + ticker)

    async def start():
        await asyncio.gather(
            *(run_job(ex, repo, clock, "v3:" + t + ":entry") for t in ["MU", "BE", "ONDS"])
        )

    asyncio.run(start())
    with repo.transaction(write=False) as db:
        active = CapitalLedger.groups(db, "DU_TEST")
    assert len(active) == 2
    assert sum(D(g["budget_usd"]) for g in active) <= 4000


def test_sell_budget_uses_bid_not_aggressive_limit(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    b.prices["MU"] = D("100.50")
    open_trade(repo, rev, "MU", "sell", direction="SHORT")
    asyncio.run(run_job(ex, repo, clock, "sell:entry"))
    assert b.sent[0]["quantity"] == 19
    assert b.sent[0]["sizing_price"] == "100.50"
    assert D(b.sent[0]["limit_price"]) < D("100.50")


def test_capped_partial_cancel_retries_only_remaining_and_stops(tmp_path):
    clock, repo, rev, ex, b = setup_shared(tmp_path)
    b.prices.update(MU=D(200), BE=D(70))
    cfg = TradingConfig(hedge_enabled=True, hedge_ratio=D(2), margin_index_etf="BE")
    open_trade(repo, rev, "MU", "partial", cfg, direction="SHORT")
    asyncio.run(run_job(ex, repo, clock, "partial:entry"))
    b.mode = "unfilled"
    asyncio.run(ex.step("partial:hedge:entry"))
    attempt = b.sent[-1]
    b.positions[attempt["contract"]["con_id"]] = 10
    b.sink(
        "fill",
        dict(
            account="DU_TEST",
            client_id=attempt["client_id"],
            order_id=attempt["order_id"],
            order_ref=attempt["order_ref"],
            con_id=attempt["contract"]["con_id"],
            exec_id="PARTIAL.01",
            quantity="10",
            cum_qty="10",
            price="69",
            side="BUY",
            time=clock().isoformat(),
        ),
    )
    b.sink(
        "order",
        dict(
            order_id=attempt["order_id"],
            client_id=attempt["client_id"],
            order_ref=attempt["order_ref"],
            status="Cancelled",
            filled="10",
        ),
    )
    b.mode = "fill"
    clock.advance()
    asyncio.run(run_job(ex, repo, clock, "partial:hedge:entry"))
    assert len(b.sent) == 3
    assert b.sent[-1]["quantity"] == 32
    fills = repo.fills("partial:hedge:entry")
    assert sum(D(f["quantity"]) * D(f["price"]) for f in fills) <= 3000
    assert repo.require("jobs", "partial:hedge:entry")["state"] == "DONE"
    sent = len(b.sent)
    b.prices["BE"] = D(20)
    asyncio.run(ex.step("partial:hedge:entry"))
    assert len(b.sent) == sent
