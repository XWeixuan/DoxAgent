import asyncio
import time
from decimal import Decimal

import pytest

from doxagent.trade_execution import management
from doxagent.trade_execution.strategy import manual_exit_parameters, validate_exit_pricing
from tests.test_dynamic_ownership_exit_guard import opened, request
from tests.test_trade_execution import run_job
from tests.test_trade_execution import setup as setup


def book(bid="100", ask="100.05"):
    return dict(bid=bid, ask=ask, bid_size="100", ask_size="100",
                bid_received_at=time.time(), ask_received_at=time.time(), market_data_type=1)


RULES = [dict(low_edge="0", increment="0.01")]


@pytest.mark.parametrize("side,mode,offset,expected", [
    ("SELL", "MIDPOINT", None, "100.03"),
    ("BUY", "MIDPOINT", None, "100.02"),
    ("SELL", "OFFSET", "0.001", "99.90"),
    ("BUY", "OFFSET", "0.001", "100.15"),
    ("SELL", "OFFSET", "0", "100"),
    ("BUY", "OFFSET", "0", "100.05"),
])
def test_pricing_rounds_inside_authorized_concession(side, mode, offset, expected):
    policy = dict(mode=mode)
    if offset is not None:
        policy["offset"] = offset
    result = manual_exit_parameters(policy, book(), side, RULES, 5)
    assert Decimal(result["limit_price"]) == Decimal(expected)
    if mode == "OFFSET":
        limit, cap = Decimal(result["limit_price"]), Decimal(result["raw_cap"])
        assert limit <= cap if side == "BUY" else limit >= cap


@pytest.mark.parametrize("policy", [
    {}, {"mode": "MKT"}, {"mode": "OFFSET"},
    {"mode": "OFFSET", "offset": "-0.001"},
    {"mode": "OFFSET", "offset": "0.006"},
    {"mode": "OFFSET", "offset": "NaN"},
    {"mode": "OFFSET", "offset": "Infinity"},
    {"mode": "MIDPOINT", "offset": "0"},
])
def test_invalid_request_never_enters_inbox(setup, policy):
    _, repo, _, _, _ = setup
    with pytest.raises(ValueError, match="INVALID_EXIT_PRICING"):
        management.submit(repo, dict(request(repo), exit_pricing=policy))
    assert repo.journal.values(management.PENDING) == []


@pytest.mark.parametrize("change", [dict(ask=None), dict(ask_received_at=0),
                                   dict(bid="102"), dict(ask_size="0")])
def test_midpoint_missing_stale_or_crossed_book_waits(change):
    quote = dict(book(), **change)
    assert manual_exit_parameters(dict(mode="MIDPOINT"), quote, "SELL", RULES, 5) is None


def test_offset_requires_only_execution_side():
    quote = dict(book(), ask=None, ask_size="0")
    assert manual_exit_parameters(dict(mode="OFFSET", offset=".001"), quote,
                                  "SELL", RULES, 5)["limit_price"] == "99.90"


@pytest.mark.parametrize("policy,expected", [
    (dict(mode="MIDPOINT"), "110.03"),
    (dict(mode="OFFSET", offset="0.001"), "109.89"),
])
def test_manual_policy_persists_and_normal_executor_accounts_exit(setup, policy, expected):
    clock, repo, executor, broker = opened(setup)
    initial = len(broker.sent)
    broker.quote_price = 110
    broker.quote = lambda *a, **kw: book("110", "110.05")
    body = dict(request(repo), exit_pricing=policy)
    pending = management.submit(repo, body)
    receipt = management.apply(repo, pending)
    assert receipt == management.apply(repo, pending)
    assert management.view(repo, "trade:A")["exit_pricing"] == policy
    assert repo.require("executions", "trade:A")["manual_exit_pricing"] == policy
    asyncio.run(run_job(executor, repo, clock, "trade:A:exit"))
    sent = broker.sent[initial:]
    assert len(sent) == 1
    assert sent[0]["order_type"] == "LMT"
    assert Decimal(sent[0]["limit_price"]) == Decimal(expected)
    assert repo.require("lots", "trade:A")["remaining_qty"] == 0
    assert repo.fills("trade:A:exit")
    assert broker.positions[9939] == "50"


def test_midpoint_wait_does_not_consume_failure_budget_and_recovers(setup):
    clock, repo, executor, broker = opened(setup)
    body = dict(request(repo), exit_pricing=dict(mode="MIDPOINT"))
    management.apply(repo, management.submit(repo, body))
    initial = len(broker.sent)
    broker.quote = lambda *a, **kw: dict(book(), ask=None)
    asyncio.run(executor.step("trade:A:exit"))
    job = repo.require("jobs", "trade:A:exit")
    assert job["state"] == "WAIT_QUOTE" and job["failures"] == 0
    assert len(broker.sent) == initial
    broker.quote = lambda *a, **kw: book()
    asyncio.run(run_job(executor, repo, clock, "trade:A:exit"))
    assert repo.require("lots", "trade:A")["remaining_qty"] == 0


def test_policy_cannot_change_after_exit_started(setup):
    _, repo, _, _ = opened(setup)
    management.apply(repo, management.submit(repo, request(repo)))
    body = dict(request(repo, rid="changed"), exit_pricing=dict(mode="MIDPOINT"))
    with pytest.raises(ValueError, match="ALREADY_STARTED"):
        management.apply(repo, management.submit(repo, body))
    assert repo.require("executions", "trade:A").get("manual_exit_pricing") is None


def test_failed_exit_cannot_be_unlocked_by_pricing(setup):
    _, repo, _, _ = opened(setup)
    repo.finish(repo.require("jobs", "trade:A:exit"), "BROKER_REJECTED")
    body = dict(request(repo), exit_pricing=dict(mode="MIDPOINT"))
    with pytest.raises(ValueError, match="REQUIRES_REVIEW"):
        management.apply(repo, management.submit(repo, body))
    assert repo.require("jobs", "trade:A:exit")["state"] == "FAILED"


def test_failed_resume_cannot_smuggle_pricing(setup):
    _, repo, _, _, _ = setup
    body = dict(request(repo, action="RESUME_FAILED_EXIT"), exit_pricing=dict(mode="MIDPOINT"))
    with pytest.raises(ValueError, match="REQUIRES_EARLY_EXIT"):
        management.submit(repo, body)


def test_policy_validation_default():
    assert validate_exit_pricing(None) is None
    assert validate_exit_pricing(dict(mode="OFFSET", offset=".005"))["offset"] == "0.005"


def test_group_legs_ordered_and_other_group_unchanged(tmp_path):
    from doxagent.trade_execution.planning import TradingConfig
    from tests.test_trade_execution_shared_equity import setup_shared
    from tests.test_trade_groups_capital import open_trade

    clock, repo, revision, executor, broker = setup_shared(tmp_path)
    broker.symbols = {**broker.symbols, "SOXX": 100001}
    broker.prices["SOXX"] = Decimal(100)
    cfg = TradingConfig(hedge_enabled=True, margin_index_etf="SOXX")
    open_trade(repo, revision, "MU", "group:A", cfg)
    for suffix in (":entry", ":hedge:entry"):
        asyncio.run(run_job(executor, repo, clock, "group:A" + suffix))
    open_trade(repo, revision, "BE", "group:B")
    asyncio.run(run_job(executor, repo, clock, "group:B:entry"))
    other = repo.require("lots", "group:B")["remaining_qty"]
    start = len(broker.sent)
    body = dict(action="EARLY_EXIT", execution_id="group:A", request_id="mid-group",
                account="DU_TEST", actor="operator", reason="test",
                exit_pricing=dict(mode="MIDPOINT"))
    management.apply(repo, management.submit(repo, body))
    asyncio.run(executor.step("group:A:hedge:exit"))
    assert len(broker.sent) == start
    for suffix in (":exit", ":hedge:exit"):
        asyncio.run(run_job(executor, repo, clock, "group:A" + suffix))
    assert [(a["contract"]["symbol"], a["side"], a["order_type"])
            for a in broker.sent[start:]] == [("MU", "SELL", "LMT"), ("SOXX", "BUY", "LMT")]
    assert repo.require("executions", "group:A")["group_state"] == "CLOSED"
    assert repo.require("lots", "group:B")["remaining_qty"] == other
    assert repo.require("executions", "group:B").get("manual_exit_pricing") is None


def test_automatic_exit_already_quoting_rejects_policy_change(setup):
    from datetime import datetime

    clock, repo, executor, broker = opened(setup)
    clock.value = datetime.fromisoformat(repo.require("lots", "trade:A")["scheduled_exit"])
    initial = len(broker.sent)
    body = dict(request(repo), exit_pricing=dict(mode="MIDPOINT"))
    pending = management.submit(repo, body)

    def apply_while_quoting(*args, **kwargs):
        with pytest.raises(ValueError, match="ALREADY_STARTED"):
            management.apply(repo, pending)
        return book()

    broker.quote = apply_while_quoting
    asyncio.run(executor.step("trade:A:exit"))
    assert len(broker.sent) == initial + 1
    assert broker.sent[-1]["limit_price"] == "99.50"
    assert repo.require("executions", "trade:A").get("manual_exit_pricing") is None
