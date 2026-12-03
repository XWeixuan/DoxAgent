from copy import deepcopy

import pytest

from doxagent.settings import DoxAgentSettings
from doxagent.persistent_runtime_v2.future_model_profiles import configured_rounds
from doxagent.persistent_runtime_v2.openrouter import HAIKU_MODEL, RuntimeRecallOpenRouterClient
from doxagent.persistent_runtime_v2.transport import RuntimeResponsesError, RuntimeResponsesResult
from tests.test_w2_r1_openrouter import bailian


def client(enabled):
    return RuntimeRecallOpenRouterClient(
        bailian(), api_key="offline", openai_api_key="offline",
        w1_haiku_primary=enabled,
        round_overrides=configured_rounds(DoxAgentSettings(
            _env_file=None, persistent_runtime_v2_api_profile="openai_luna_all_high")),
    )


def test_swap_preserves_complete_provider_contracts_and_w2():
    old, new = client(False), client(True)
    try:
        before, after = old.model_settings(), new.model_settings()
        expected = deepcopy(before)
        for key in ("W1:R1", "W1:R2", "W1:R3"):
            name = "recall_fallback" if key.endswith(":R1") else "case_fallback"
            expected["rounds"][key], expected[name][key] = expected[name][key], expected["rounds"][key]
            assert after["rounds"][key]["model"] == HAIKU_MODEL
            assert "service_tier" not in after["rounds"][key]
            assert after[name][key]["provider"] == "openai"
        assert after == expected
        assert old.model_settings() == before
        assert new.model_settings() == after  # Repeat publication never swaps back.
    finally:
        old.close(); new.close()


@pytest.mark.parametrize("round_name", ["R1", "R2", "R3"])
@pytest.mark.parametrize("failure", ["provider_balance_unavailable", "provider_rate_limited"])
def test_haiku_failure_uses_frozen_luna_fallback(tmp_path, monkeypatch, round_name, failure):
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.repository import SQLitePersistentRuntimeV2Repository
    from doxagent.persistent_runtime_v2.schema import W1Round1Result, W1NoveltyResult, W1FactExtractionResult
    from doxagent.persistent_runtime_v2.service import PersistentRuntimeV2Service
    from tests.test_persistent_runtime_v2 import _FakeKnownEvents, _FakePolicies
    from tests.test_runtime_policy_direction_usage import fixture_case
    primary = client(True); calls = []
    values = {"R1": W1Round1Result(), "R2": W1NoveltyResult(result="NEW", confidence="normal", reason="ok"),
              "R3": W1FactExtractionResult(candidates=[])}
    value = values[round_name]

    class Responses:
        model = primary.model
        model_settings = primary.model_settings

        def complete(self, request):
            calls.append(request)
            if request.provider == "openrouter":
                raise RuntimeResponsesError(failure, "unavailable", retryable=False)
            return RuntimeResponsesResult(value=value, response_id="luna-success", latency_ms=1,
                                          input_tokens=10, output_tokens=5, reasoning_tokens=2, cached_input_tokens=3)

    journal = RuntimeJournal(tmp_path / "runtime.db")
    service = PersistentRuntimeV2Service(repository=SQLitePersistentRuntimeV2Repository(journal.path),
        journal=journal, responses=Responses(), known_events=_FakeKnownEvents(), policies=_FakePolicies(),
        dispatch_effects=False, max_retry_attempts=0)
    case, _ = fixture_case(); case.frozen_inputs["models"] = primary.model_settings(); service.repository.save_case(case)
    monkeypatch.setattr(service, "_parent_replay", lambda *args: ("frozen parent", '{"result":"NEW"}'))
    kwargs = dict(case=case, lane="W1", round_name=round_name, round_prompt="", payload={"frozen": "facts"},
                  output_model=type(value), schema_name="test_w1_result")
    if round_name == "R3":
        kwargs.update(inherit_context=True, previous_response_id="haiku-r2")
    try:
        service._call_with_retry(**kwargs); service._call_with_retry(**kwargs)
        assert [r.provider for r in calls] == ["openrouter", "openai"]
        assert calls[0].payload == calls[1].payload
        assert calls[0].instructions == calls[1].instructions
        assert calls[0].cache_ttl == "1h"
        assert calls[1].cache_ttl == ("12h" if round_name == "R1" else "30m")
        assert [t.model for t in service.repository.list_turns(case.case_id)] == [HAIKU_MODEL, "gpt-6-luna"]
    finally:
        service.close(); primary.close()
