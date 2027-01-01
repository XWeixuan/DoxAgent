"""Pin the validated NWD prompt and verify parent selection and initialization."""
import hashlib
from pathlib import Path
from types import SimpleNamespace

from doxagent.nwd.models import Models

SHA = "380093192ada30d96baf730f7e7fac4225433f69bfb5bfff3ccb78acd68a3b7b"


async def test_m5_exact_prompt_and_independent_root():
    raw = Path("prompts/persistent_runtime_v2/nwd_w3_trade.md").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SHA
    values = {}
    calls = []

    class Journal:
        def get(self, namespace, key):
            return values.get((namespace, key))

        def set(self, namespace, key, value):
            values[namespace, key] = value

    class Worker:
        async def run(self, request):
            calls.append(request)
            return SimpleNamespace(status="succeeded", thread_id="m5-parent", job_id="m5-root")

        async def register_template(self, job_id):
            assert job_id == "m5-root"

    model = Models(Worker(), None, Journal(), "prompts/persistent_runtime_v2")
    try:
        assert model.trade_prompt.encode() == raw
        assert model.trade_prompt.count("NWD 能力说明") == 1
        assert await model.warm("default") == "m5-parent"
        assert await model.warm("default") == "m5-parent"
        assert len(calls) == 1
        request = calls[0]
        assert request.prompt == raw.decode() + "\n仅装载指令，返回 NO_TRADE 和 reason=W3_TEMPLATE_READY。"
        assert request.task_phase == "w3_template"
        assert request.model == "gpt-6.2-sol"
        assert request.effort == "high"
        assert request.w3_service_tier == "default"
        assert request.timeout_seconds == 120
        assert not request.allow_subagents and request.read_only
        assert request.web_search_mode == "live"
        assert set(request.output_schema["properties"]) == {
            "decision", "reason", "prior_expectation", "expectation_delta"
        }
        old = Path("prompts/persistent_runtime_v2/w3/trade.md").read_text(encoding="utf8")
        assert old != model.trade_prompt
        assert request.idempotency_key == "nwd-root:" + hashlib.sha256(
            (model.trade_prompt + "default").encode()
        ).hexdigest()
    finally:
        model.close()
