"""Offline behavioral acceptance; no production clients or paid model calls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from doxagent.persistent_runtime_v2.prompts import RuntimeV2PromptSet
from doxagent.persistent_runtime_v2.schema import W4Assessment
from doxagent.persistent_runtime_v2.transport import RuntimeResponsesError
from doxagent.persistent_runtime_v2.w3_contracts import W3_V6_CONTRACT
from tests.test_lightweight_runtime import light_runtime
from tests.test_persistent_runtime_v2 import _source


def enabled(tmp_path, verdict="PASS", novelty="NEW"):
    service, journal, clock = light_runtime(tmp_path, novelty)
    service.w4_enabled = True
    prompts = replace(service.prompts, w4_r1="INDEPENDENT W4 TEST INSTRUCTIONS")
    service.prompts = prompts
    active = service.execution_bundles.get(journal.get("execution", "active"))
    service.execution_bundles.publish(prompts, assets=active["assets"],
        orchestration_revision=3, w3_contract_version=W3_V6_CONTRACT)
    original = service.responses

    class Responses:
        model = original.model
        calls = original.calls

        def complete(self, request):
            if request.output_model is W4Assessment and verdict == "FAIL":
                self.calls.append(request)
                raise RuntimeResponsesError("provider_timeout", "offline timeout", retryable=False)
            result = original.complete(request)
            if request.output_model is W4Assessment:
                return replace(result, value=W4Assessment(decision=verdict, reason="reviewed"))
            return result

    service.responses = Responses()
    source = _source().model_copy(update={"message_bus_event_time": clock[0]})
    return service, journal, source


@pytest.mark.parametrize("novelty", ["NEW", "OLD"])
@pytest.mark.parametrize("verdict", ["PASS", "DROP", "FAIL"])
@pytest.mark.parametrize("mode", ["REALTIME", "CLOSED"])
def test_routes_and_closed_two_wave_replay(tmp_path, novelty, verdict, mode):
    service, journal, source = enabled(tmp_path, verdict, novelty)
    try:
        if mode == "CLOSED":
            first = service.execute_message(source, mode=mode, phase="W1")
            assert first.route is None
            assert not service.repository.list_effects(first.case_id)
        case = service.execute_message(source, mode=mode)
        assert case.w1_final.result == novelty
        assert case.w4_status == ("FAILED" if verdict == "FAIL" else "OK")
        assert case.route.primary_route == ("W3" if novelty == "NEW" and verdict != "DROP" else "ARCHIVE")
        w4 = [r for r in service.responses.calls if r.output_model is W4Assessment]
        assert len(w4) == 1
        assert w4[0].instructions == "INDEPENDENT W4 TEST INSTRUCTIONS"
        assert w4[0].payload == {"source_message": case.source.snapshot.model_dump(mode="json")}
        assert case.frozen_inputs["w4_timing"]["additional_wait_ms"] >= 0
        if verdict == "DROP":
            assert [str(e.effect_type) for e in service.repository.list_effects(case.case_id)] == ["archive_message"]
            service.process_pending_effects()
            assert not service.repository.list_provisional("MU", case.trading_date)
            assert not journal.values("trade_intents")
            assert not journal.values("w3_operations_applied")
        if verdict == "FAIL":
            assert "provider_timeout" in case.w4_error
            assert "FAILED_PASS_THROUGH" in case.route.reason
        service.execute_message(source, mode=mode)
        assert len([r for r in service.responses.calls if r.output_model is W4Assessment]) == 1
    finally:
        service.close()


def test_light_single_sol_high_reuses_operations(tmp_path):
    from doxagent.persistent_runtime_v2.w3_models import execution_profile, preparation_profile
    from doxagent.persistent_runtime_v2.w3_threads import W3ThreadRegistry
    service, journal, source = enabled(tmp_path)
    service.lightweight_w3_sol = True
    journal.set("w3_trade_config", "mode", "dual_consensus")
    try:
        case = service.execute_message(source)
        assert case.frozen_inputs["w3_trade_mode"] == "single"
        assert execution_profile(case)["model"] == "gpt-6.2-sol"
        assert execution_profile(case)["effort"] == "high"
        assert preparation_profile(case)["model"] == "gpt-6.2-sol"
        assert execution_profile(case, phase="post_decision_operations")["model"] == "gpt-6-luna"
        service.process_pending_effects()
        service.process_pending_effects()
        stages = W3ThreadRegistry(journal)
        trade = stages.stage(case.case_id, "trade_decision")
        ops = stages.stage(case.case_id, "post_decision_operations")
        assert trade["status"] == ops["status"] == "COMMITTED"
        assert trade["thread_id"] == ops["thread_id"]
        assert stages.stage(case.case_id, "trade_decision:A") is None
        assert stages.stage(case.case_id, "trade_decision:B") is None
    finally:
        service.close()


@pytest.mark.asyncio
async def test_sol_trade_and_operations_disable_fast_mode(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from doxagent.codex_worker.schema import WorkerRunRequest
    from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
    from doxagent.settings import DoxAgentSettings
    from tests.test_codex_runtime_v2 import _AsyncSdkClient
    sdk = _AsyncSdkClient()
    monkeypatch.setattr("doxagent.codex_worker.sdk_runtime.AsyncCodex", lambda *a, **k: sdk)
    runtime = OpenAICodexRuntime(capability_secret="s" * 32, container_isolated=True,
        settings=DoxAgentSettings(ibkr_tws_enabled=False))
    request = WorkerRunRequest(
        workflow_version="persistent_runtime_w3_v1", research_lane="persistent_runtime",
        run_id="case", ticker="MU", node="persistent_runtime_w3", agent_role="w3_duty_trading_expert",
        attempt_id="trade", cutoff_at=datetime.now(UTC), prompt="offline", output_schema={"type":"object"},
        task_phase="trade_decision", w3_entry_version="w3-entry-v6", research_assets_mcp_enabled=True,
        data_mcp_enabled=False, read_only=True, allow_subagents=False, max_subagents=0,
        model="gpt-6.2-sol", effort="high", w3_service_tier="default")
    await runtime.start(request, tmp_path)
    assert sdk.thread_start_kwargs["config"]["features.fast_mode"] is True  # resident capability, actual speed is per-turn
    assert sdk.thread.turn_kwargs["turn_service_tier"] == "default"
    await runtime.start(request.model_copy(update={"attempt_id":"ops", "thread_id":sdk.thread.id,
        "task_phase":"post_decision_operations", "model":"gpt-6-luna", "effort":"max"}), tmp_path)
    assert sdk.thread.turn_kwargs["turn_service_tier"] == "default"


def test_w4_openai_wire_and_read_usage_are_supported(tmp_path):
    from doxagent.persistent_runtime_v2.openai_platform import build_request
    from doxagent.v2_read.runtime import turn_records
    service, _, source = enabled(tmp_path)
    try:
        case = service.execute_message(source)
        request = next(r for r in service.responses.calls if r.output_model is W4Assessment)
        wire, _ = build_request(replace(request, model="gpt-6-luna", provider="openai", cache_ttl="30m"))
        assert wire["text"]["format"]["schema"]["properties"]["decision"]
        turn = next(t for t in service.repository.list_turns(case.case_id) if t.lane == "W4")
        records, _ = turn_records(turn.model_dump(mode="json"), case.model_dump(mode="json"))
        assert records[0]["data"]["node_id"] == "W4"
        assert records[1]["data"]["node"] == "W4"
    finally:
        service.close()


def test_parallel_barrier_and_early_drop_does_not_interrupt_w1(tmp_path):
    service, _, source = enabled(tmp_path, "DROP")
    original = service.responses.complete
    w1_entered, w4_entered, release_w1 = Event(), Event(), Event()

    def complete(request):
        if request.metadata["lane"] == "W4":
            w4_entered.set()
            assert w1_entered.wait(5)
        elif request.metadata["round"] == "R1":
            w1_entered.set()
            assert w4_entered.wait(5)
            assert release_w1.wait(5)
        return original(request)

    service.responses.complete = complete
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            task = pool.submit(service.execute_message, source)
            assert w4_entered.wait(5)
            assert not task.done()
            saved = service.repository.get_case_by_source(source.source_message_id)
            assert not service.repository.list_effects(saved.case_id)
            release_w1.set()
            case = task.result(timeout=10)
            assert case.w1_final.result == "NEW"
            assert case.w4_result.decision == "DROP"
            assert any(r.metadata["lane"] == "W1" and r.metadata["round"] == "R2" for r in service.responses.calls)
    finally:
        release_w1.set()
        service.close()


def test_w4_independent_xhigh_ignores_w1_r2_settings(tmp_path):
    service, _, source = enabled(tmp_path)
    try:
        case = service.execute_message(source)
        case.frozen_inputs["models"]["rounds"] = {"W1:R2": dict(
            model="gpt-6-luna", reasoning_effort="high", provider="openai",
            transport="responses_json_schema", service_tier="fast", cache_ttl="30m",
            output_contract="w1-contract", case_cache_layout="w1-cache")}
        settings = service._round_model_settings(case, "W4", "R1")
        assert settings["model"] == "gpt-6-luna"
        assert settings["reasoning_effort"] == "xhigh" and settings["service_tier"] == "fast"
        assert "output_contract" not in settings and "case_cache_layout" not in settings
        count = len(service.responses.calls)
        case.w4_result = None
        case.w4_status = None
        assert service._run_w4_hot(case).decision == "PASS"
        assert len(service.responses.calls) == count
    finally:
        service.close()


def test_w4_drop_does_not_hide_w1_failure(tmp_path):
    service, _, source = enabled(tmp_path, "DROP")
    original = service.responses.complete

    def complete(request):
        if request.metadata["lane"] == "W1" and request.metadata["round"] == "R2":
            raise RuntimeResponsesError("w1_unavailable", "offline W1 failure", retryable=False)
        return original(request)

    service.responses.complete = complete
    try:
        case = service.execute_message(source)
        assert case.error_code == "w1_unavailable"
        assert case.status == "UNAVAILABLE"
        assert case.w4_result.decision == "DROP"
        assert case.route is None
        assert not service.repository.list_effects(case.case_id)
    finally:
        service.close()


def test_w4_lost_lease_is_not_business_fail_open(tmp_path):
    from doxagent.persistent_runtime_v2.journal import LeaseLost

    service, _, source = enabled(tmp_path)

    def lost(case):
        raise LeaseLost("offline fenced owner")

    service._run_w4_hot = lost
    try:
        with pytest.raises(LeaseLost):
            service.execute_message(source)
        case = service.repository.get_case_by_source(source.source_message_id)
        assert case.route is None
        assert not service.repository.list_effects(case.case_id)
    finally:
        service.close()


@pytest.mark.parametrize("mode", ["REALTIME", "CLOSED"])
@pytest.mark.parametrize("novelty", ["NEW", "OLD"])
@pytest.mark.parametrize("source_id", ["corporate_ir_press_releases", "financial_times_massive", "stocktwits_messages", "nrc_news_releases"])
def test_source_exemption_is_frozen_without_model_receipt(tmp_path, monkeypatch, mode, novelty, source_id):
    from doxagent.persistent_runtime_v2 import w4_config
    service, journal, source = enabled(tmp_path, "FAIL", novelty)
    source.source_id = source_id
    try:
        case = service.execute_message(source, mode=mode, phase="W1" if mode == "CLOSED" else "ALL")
        assert case.w4_status == "SKIPPED_SOURCE" and case.w4_result is None
        assert case.w4_exemption["source_id"] == source_id
        assert len(case.frozen_inputs["w4_config"]["exempt_sources"]) == 55
        assert not [t for t in service.repository.list_turns(case.case_id) if t.lane == "W4"]
        assert not [r for r in service.responses.calls if r.metadata["lane"] == "W4"]
        monkeypatch.setattr(w4_config, "EXEMPT_SOURCES", {})
        service.w4_enabled = False
        service.w4_reasoning_effort = "low"
        resumed = service.execute_message(source, mode=mode)
        assert resumed.w1_final.result == novelty
        assert resumed.w4_status == "SKIPPED_SOURCE"
        assert resumed.route.primary_route == ("W3" if novelty == "NEW" else "ARCHIVE")
        assert "w4=SKIPPED_SOURCE" in resumed.route.reason
        assert not [r for r in service.responses.calls if r.metadata["lane"] == "W4"]
    finally:
        service.close()


def test_exemption_exact_ids_and_independent_effort(tmp_path):
    import json
    from pathlib import Path
    from doxagent.persistent_runtime_v2.w4_config import EXEMPT_SOURCES
    audit = json.loads((Path(__file__).parents[1]/"docs/w4-release-20261203/source-exemptions.json").read_text())
    assert set(EXEMPT_SOURCES) == set(audit["explicit"]) | set(audit["rank_31_80"])
    assert len(audit["rank_31_80"]) == 50 and len(EXEMPT_SOURCES) == 55
    assert not {"google_news_search_rss", "yahoo_finance_news", "unknown_new_source"} & EXEMPT_SOURCES.keys()
    service, _, source = enabled(tmp_path)
    try:
        service.w4_reasoning_effort = "xhigh"
        case = service.execute_message(source)
        w4 = next(r for r in service.responses.calls if r.metadata["lane"] == "W4")
        assert w4.model == "gpt-6-luna" and w4.reasoning_effort == "xhigh"
        assert w4.metadata["service_tier"] == "fast"
        w1_settings = service._round_model_settings(case, "W1", "R2")
        assert w1_settings["reasoning_effort"] == "medium"  # original fixture, unchanged by W4
        service.w4_reasoning_effort = "low"
        assert service._round_model_settings(case, "W4", "R1")["reasoning_effort"] == "xhigh"
    finally:
        service.close()


@pytest.mark.asyncio
async def test_per_case_rate_preserves_fast_lane_and_resident_operations(tmp_path, monkeypatch):
    from datetime import UTC, datetime
    from doxagent.codex_worker.schema import WorkerRunRequest
    from doxagent.codex_worker.sdk_runtime import OpenAICodexRuntime
    from doxagent.settings import DoxAgentSettings
    from tests.test_codex_runtime_v2 import _AsyncSdkClient
    sdk = _AsyncSdkClient()
    monkeypatch.setattr("doxagent.codex_worker.sdk_runtime.AsyncCodex", lambda *a, **k: sdk)
    runtime = OpenAICodexRuntime(capability_secret="s" * 32, container_isolated=True,
        settings=DoxAgentSettings(ibkr_tws_enabled=False))
    base = WorkerRunRequest(workflow_version="persistent_runtime_w3_v1", research_lane="persistent_runtime",
        run_id="case", ticker="MU", node="persistent_runtime_w3", agent_role="w3_duty_trading_expert",
        attempt_id="ordinary", cutoff_at=datetime.now(UTC), prompt="offline", output_schema={"type":"object"},
        task_phase="trade_decision", w3_entry_version="w3-entry-v6", research_assets_mcp_enabled=True,
        data_mcp_enabled=False, model="gpt-6.2-sol", effort="high", w3_service_tier="default")
    await runtime.start(base, tmp_path)
    assert sdk.thread.turn_kwargs["turn_service_tier"] == "default"
    # Same native resident/config is reused; speed applies to each actual Turn.
    for phase, tier in [("trade_decision", "fast"), ("post_decision_operations", "fast")]:
        request = base.model_copy(update=dict(attempt_id=phase, thread_id=sdk.thread.id,
            task_phase=phase, w3_service_tier=tier,
            model="gpt-6-luna" if phase == "post_decision_operations" else "gpt-6.2-sol"))
        await runtime.start(request, tmp_path)
        assert sdk.thread.turn_kwargs["turn_service_tier"] == ("default" if phase == "post_decision_operations" else "fast")


@pytest.mark.parametrize("source", ["sec_edgar", "corporate_ir_press_releases", "financial_times_massive", "google_news_search_rss"])
def test_light_sol_rate_is_frozen_and_source_fast_takes_precedence(tmp_path, source):
    service, journal, message = enabled(tmp_path)
    service.lightweight_w3_sol = True
    service._w3_agent._fast_source_ids = frozenset(["sec_edgar", "corporate_ir_press_releases"])
    message.source_id = source
    journal.set("w3_trade_config", "mode", "dual_consensus")
    try:
        case = service.execute_message(message)
        fast = source in service._w3_agent._fast_source_ids
        assert case.frozen_inputs["w3_execution_profile"]["service_tier"] == ("fast" if fast else "default")
        assert case.frozen_inputs["w3_model_route"]["route"] == ("source_fast" if fast else "lightweight_sol")
        assert case.frozen_inputs["w3_trade_mode"] == "single"
    finally:
        service.close()
