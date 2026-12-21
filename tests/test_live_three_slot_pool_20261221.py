"""LIVE configuration acceptance, run against the extracted production image source."""

import asyncio
from decimal import Decimal as D

import pytest

from doxagent.trade_execution import groups
from doxagent.trade_execution.capital import CapitalLedger
from doxagent.trade_execution.configuration import ExecutionConfiguration
from doxagent.trade_execution.planning import TradingConfig
from tests.test_trade_account_quota import live_setup
from tests.test_trade_execution import run_job
from tests.test_trade_groups_capital import open_trade


def fund_pool(repo, account, identity="pool-4600"):
    ledger = CapitalLedger(repo)
    before = ledger.book(account)
    # Target is effective principal + realized PnL, never erase PnL or fees.
    old = repo.journal.get("execution_capital_desired", "LIVE")
    principal = (
        D(old["amount"]) if old and old["identity"] == identity else D(4600) - before["realized"]
    )
    # Use the same desired/applied channel as the existing account-capital API.
    repo.journal.set(
        "execution_capital_desired",
        "LIVE",
        dict(
            identity=identity,
            amount=str(principal),
            account=account,
            reason="authorized effective MAIN pool 4600",
            actor="test-authorized-user",
        ),
    )
    ExecutionConfiguration(repo.journal).apply(repo)
    assert repo.journal.get("execution_capital_applied", "LIVE")["identity"] == identity
    assert ledger.book(account)["equity"] == 4600
    ledger.set_ticker_limit(account, 3, "authorized three slots")
    return principal


@pytest.mark.parametrize("pnl", ["0", "69.556253", "-200.25"])
def test_effective_pool_allocation_preserves_pnl_fees_and_is_idempotent(tmp_path, pnl):
    clock, repo, rev, ex, b = live_setup(tmp_path, 2)
    ledger = CapitalLedger(repo)
    ledger.allocate("U_TEST", 4000, "prior4000", "prior allocation")
    ledger.adjust("U_TEST", pnl, "net-history", "historical net PnL", clock().isoformat())
    ledger.set_main_limit("U_TEST", 1500, "keep U")
    ledger.set_short_margin_limit("U_TEST", 2000, 700, "keep short policy")
    before = ledger.book("U_TEST")
    target = fund_pool(repo, "U_TEST")
    after = ledger.book("U_TEST")
    assert target == D(4600) - D(pnl)
    assert after["equity"] == 4600 and after["realized"] == before["realized"]
    assert after["cash_debits"] == before["cash_debits"]
    assert after["cash"] - before["cash"] == 4600 - before["equity"]
    with repo.transaction(write=False) as db:
        count = db.execute("SELECT count(*) FROM te_capital_events").fetchone()[0]
    ledger.allocate("U_TEST", target, "allocation:pool-4600", "authorized effective MAIN pool 4600")
    assert ledger.book("U_TEST") == after
    with repo.transaction(write=False) as db:
        assert db.execute("SELECT count(*) FROM te_capital_events").fetchone()[0] == count
    limits = repo.journal.get("execution_account_limits", "U_TEST")
    assert limits["max_concurrent_tickers"] == 3
    assert D(limits["margin_main_limit_usd"]) == 1500
    assert D(limits["short_margin_threshold_usd"]) == 2000
    assert D(limits["short_margin_cap_usd"]) == 700
    assert repo.journal.get("execution_account_limits", "DU_TEST") is None


@pytest.mark.parametrize("ratio", [None, "1", "10"])
@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_three_concurrent_groups_receive_full_main_cap_fourth_denied_and_hedges_owned(
    tmp_path, ratio, direction
):
    clock, repo, rev, ex, b = live_setup(tmp_path, 2)
    fund_pool(repo, "U_TEST")
    b.symbols = {**b.symbols, "TQQQ": 20}
    b.prices.update(MU=D(200), BE=D(200), ONDS=D(200), TQQQ=D(100))
    cfg = TradingConfig(
        environment="LIVE",
        hedge_enabled=ratio is not None,
        hedge_ratio=D(ratio or "1"),
        margin_index_etf="TQQQ",
    )
    for i, ticker in enumerate(["MU", "BE", "ONDS"]):
        # Shared ETF, including opposite virtual directions in the same account.
        side = direction if i != 1 else ("SHORT" if direction == "LONG" else "LONG")
        open_trade(repo, rev, ticker, "new:" + ticker, cfg, side)

    async def entries(suffix):
        # All jobs share one simulated wall clock, just like the production scheduler.
        # Advancing once per individual busy job would invent minutes of queue delay.
        ids = ["new:" + t + suffix for t in ["MU", "BE", "ONDS"]]
        for _ in range(100):
            await asyncio.gather(
                *(
                    ex.step(j)
                    for j in ids
                    if repo.require("jobs", j)["state"] not in {"DONE", "FAILED"}
                )
            )
            if all(repo.require("jobs", j)["state"] in {"DONE", "FAILED"} for j in ids):
                return
            clock.advance(1)
        pytest.fail("concurrent entries did not settle")

    asyncio.run(entries(":entry"))
    if ratio is not None:
        asyncio.run(entries(":hedge:entry"))
    values = [repo.require("executions", "new:" + t) for t in ["MU", "BE", "ONDS"]]
    assert all(
        g["budget_ticker_limit"] == 3
        and D(g["plan"]["main_cap"]) == 1500
        and D(g["hedge_hard_cap_usd"]) == 2250
        for g in values
    )
    assert sum(D(g["budget_usd"]) for g in values) <= 4600
    assert all(
        D(g["fee_reserve_usd"])
        == (D("1.5") if ratio is None else D("3") if ratio == "1" else D("3.75"))
        for g in values
    )
    for a in b.sent:
        assert a["quantity"] >= 1
        assert D(a["quantity"]) * D(a["sizing_price"]) <= (
            2250 if ":hedge:" in a["job_id"] else 1500
        )
    sent = len(b.sent)
    open_trade(repo, rev, "OTHER", "fourth", cfg)
    asyncio.run(run_job(ex, repo, clock, "fourth:entry"))
    assert len(b.sent) == sent and not repo.attempts("fourth:entry")
    assert repo.require("executions", "fourth")["entry_reason"] == "PORTFOLIO_CAPACITY_EXHAUSTED"
    if ratio is not None:

        def signed_hedges(ids):
            return sum(
                repo.require("lots", "new:" + t + ":hedge")["remaining_qty"]
                * repo.require("lots", "new:" + t + ":hedge")["sign"]
                for t in ids
            )

        assert b.positions[20] == signed_hedges(["MU", "BE", "ONDS"])
    for ticker in ["MU", "BE", "ONDS"]:
        with repo.transaction() as db:
            groups.request_exit(db, "new:" + ticker, clock().isoformat(), "TEST")
        asyncio.run(run_job(ex, repo, clock, "new:" + ticker + ":exit"))
        if ratio is not None:
            asyncio.run(run_job(ex, repo, clock, "new:" + ticker + ":hedge:exit"))
        assert repo.require("executions", "new:" + ticker)["group_state"] == "CLOSED"
        if ratio is not None:
            assert b.positions[20] == signed_hedges(["MU", "BE", "ONDS"])
    assert all(v == 0 for v in b.positions.values())


def test_pending_three_orders_reserve_budget_before_fills_and_fourth_cannot_enter(tmp_path):
    clock, repo, rev, ex, b = live_setup(tmp_path, 2)
    fund_pool(repo, "U_TEST")
    b.mode = "unfilled"
    for t in ["MU", "BE", "ONDS", "OTHER"]:
        open_trade(repo, rev, t, "pending:" + t, TradingConfig(environment="LIVE"))

    async def start():
        await asyncio.gather(*(ex.step("pending:" + t + ":entry") for t in ["MU", "BE", "ONDS"]))

    asyncio.run(start())
    asyncio.run(ex.step("pending:OTHER:entry"))
    assert len(b.sent) == 3
    with repo.transaction(write=False) as db:
        active = CapitalLedger.groups(db, "U_TEST")
        assert len(active) == 3 and sum(D(g["budget_usd"]) for g in active) == D("4504.5")
        assert (
            db.execute(
                "SELECT count(*) FROM te_attempts WHERE state NOT IN ('SETTLED','NOT_SENT')"
            ).fetchone()[0]
            == 3
        )
    assert (
        repo.require("executions", "pending:OTHER")["entry_reason"]
        == "PORTFOLIO_CAPACITY_EXHAUSTED"
    )


def test_old_two_slot_group_frozen_while_two_new_full_groups_and_margin_checks_remain(tmp_path):
    clock, repo, rev, ex, b = live_setup(tmp_path, 2)
    ledger = CapitalLedger(repo)
    ledger.allocate("U_TEST", 4000, "original4000", "prior config")
    cfg = TradingConfig(environment="LIVE")
    open_trade(repo, rev, "MU", "old", cfg)
    asyncio.run(run_job(ex, repo, clock, "old:entry"))
    old = repo.require("executions", "old")
    lot = repo.require("lots", "old")
    fund_pool(repo, "U_TEST")
    for t in ["BE", "ONDS"]:
        open_trade(repo, rev, t, "after:" + t, cfg)
        asyncio.run(run_job(ex, repo, clock, "after:" + t + ":entry"))
        assert D(repo.require("executions", "after:" + t)["plan"]["main_cap"]) == 1500
    assert repo.require("executions", "old") == old
    assert repo.require("lots", "old") == lot
    assert old["budget_ticker_limit"] == 2
    assert all(
        repo.require("executions", "after:" + t)["budget_ticker_limit"] == 3 for t in ["BE", "ONDS"]
    )


def test_larger_pool_does_not_bypass_broker_margin_reserve(tmp_path):
    clock, repo, rev, ex, b = live_setup(tmp_path, 2)
    fund_pool(repo, "U_TEST")
    b.available = D(1000)
    open_trade(repo, rev, "MU", "margin", TradingConfig(environment="LIVE"))
    asyncio.run(run_job(ex, repo, clock, "margin:entry"))
    assert not b.sent
    assert repo.require("executions", "margin")["entry_reason"] == "INSUFFICIENT_MARGIN"
