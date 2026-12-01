import asyncio
from types import SimpleNamespace

import pytest
from mcp import types

from doxagent.codex_worker.w3_market import W3MarketPreparer
from doxagent.mcp.w3_research_server import ResearchMcp
from doxagent.persistent_runtime_v2.w3 import CodexW3AgentRunner


@pytest.mark.asyncio
async def test_disabled_market_never_schedules_or_fetches_even_with_broker_enabled():
    class Provider:
        def history(self, *args):
            pytest.fail("disabled W3 touched broker")

        def close(self):
            pass

    market = W3MarketPreparer(None, SimpleNamespace(ibkr_tws_enabled=True), Provider())
    market.warm_fixed("MU")
    market.start({"case_id": "c", "ticker": "MU"})
    await market.prepare_fixed("MU")
    await market.run("c")
    assert market.view({}, {}) == {"status": "DISABLED"}
    with pytest.raises(RuntimeError, match="disabled"):
        await market.request("MU", "5 mins", "14400 S")
    await asyncio.sleep(0)
    assert not market.tasks and not market.fixed_tasks and not market.requests
    await market.close()


@pytest.mark.asyncio
async def test_hidden_market_rejects_cached_tool_without_touching_context():
    server = ResearchMcp(None, "secret")
    assert {t.name for t in server.tools} == {"catalog", "search", "read"}
    result = await server.call_tool(None, types.CallToolRequestParams(
        name="market_view", arguments={"context_ref": "stale-context"}
    ))
    assert result.is_error and "TOOL_DISABLED" in result.content[0].text


def test_disabled_runner_does_not_depend_on_market_transport_but_keeps_release(tmp_path):
    class Worker:
        stopped = []

        async def start_w3_market(self, *args):
            pytest.fail("disabled runner called snapshot transport")

        async def stop_w3_market(self, case_id):
            self.stopped.append(case_id)

    worker = Worker()
    runner = CodexW3AgentRunner(worker=worker, workspace=None, context_provider=None,
                               prompt_root=tmp_path)
    try:
        runner.start_market(None)
        runner.queue_market(None)
        runner.stop_market("c")
        assert worker.stopped == ["c"]
    finally:
        runner.close()
