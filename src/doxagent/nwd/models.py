"""NWD composes established transports without ordinary W1/Case orchestration."""

import asyncio
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from doxagent.codex_worker.schema import W3PrepareRequest, W3TimeAwarenessContext, WorkerRunRequest
from doxagent.persistent_runtime_v2.transport import RuntimeResponsesRequest
from doxagent.persistent_runtime_v2.w3_contracts import W3DirectionDecision

from .schema import W4NResult


class Models:
    @staticmethod
    def trade_job_id(case):
        run = "nwd-" + case["case_id"].split(":")[-1]
        return hashlib.sha256((run + ":" + case["case_id"] + ":trade").encode()).hexdigest()

    def __init__(self, worker, responses, journal, prompt_root):
        self.worker, self.responses, self.journal = worker, responses, journal
        root = Path(prompt_root)
        self.w4_prompt = (root / "w4_r1.md").read_text(encoding="utf-8") + (
            "\n从给定候选证券中选择唯一最值得进一步研判的目标。"
            "PASS 时 target_ticker 必须为候选代码，"
            "DROP 时必须为 null；其余业务标准不变。只输出 decision、reason、target_ticker。"
        )
        self.trade_prompt = (root / "w3/trade.md").read_text(encoding="utf-8") + (
            "\nNWD 能力说明：无 W1/W2、D1/D2、Policy 或内部研究；不恢复这些资料。"
            "可正常使用 Web Search。仅完成 Trade，不执行 Operations。不下单。"
        )
        self.root_lock = asyncio.Lock()
        # Network waits never consume the shared W3 loop's default IO executor.
        self.w4_executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="nwd-w4n")

    async def w4n(self, case):
        request = RuntimeResponsesRequest(
            instructions=self.w4_prompt,
            payload={"source_message": case["message"], "candidates": case["candidates"]},
            output_model=W4NResult,
            schema_name="nwd_assessment",
            model="gpt-6-luna",
            reasoning_effort="high",
            timeout_seconds=60,
            provider="openai",
            transport="responses_json_schema",
            cache_ttl="30m",
            metadata={"lane": "W4", "round": "R1", "runtime": "nwd", "service_tier": "fast"},
        )

        def send():
            from datetime import UTC

            from .schema import Publication

            if case.get("publication"):
                reason = Publication.model_validate(case["publication"]).admission(
                    datetime.now(UTC), case.get("freshness_seconds", 60)
                )
                if reason:
                    raise TimeoutError("NWD_INPUT_EXPIRED_BEFORE_W4N:" + reason)
            return self.responses.complete(request)

        result = await asyncio.get_running_loop().run_in_executor(self.w4_executor, send)
        value = result.value
        if value.target_ticker and value.target_ticker not in {
            c["ticker"] for c in case["candidates"]
        }:
            raise ValueError("W4N_TARGET_OUTSIDE_CANDIDATES")
        return value.model_dump(), {
            "response_id": result.response_id,
            "latency_ms": result.latency_ms,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "provider_usage": result.provider_usage,
        }

    def request(self, case, **updates):
        return WorkerRunRequest(
            workflow_version="persistent_runtime_w3_v1",
            research_lane="persistent_runtime",
            run_id="nwd-" + case["case_id"].split(":")[-1],
            ticker=case.get("target_ticker") or "NWD",
            cutoff_at=case.get("created_at", "2000-01-01T00:00:00Z"),
            node="persistent_runtime_w3",
            agent_role="w3_duty_trading_expert",
            attempt_id="trade",
            task_phase="trade_decision",
            model="gpt-6.2-sol",
            effort="high",
            w3_service_tier=case["service_tier"],
            read_only=True,
            data_mcp_enabled=False,
            research_assets_mcp_enabled=False,
            web_search_mode="live",
            w3_harness_profile="w3-lean-v2",
            w3_entry_version="w3-entry-v6",
            allow_subagents=False,
            max_subagents=0,
            execution_lane="background",
            timeout_seconds=120,
            output_schema=W3DirectionDecision.model_json_schema(),
            prompt="",
            **updates,
        )

    async def warm(self, service_tier):
        key = hashlib.sha256((self.trade_prompt + service_tier).encode()).hexdigest()
        async with self.root_lock:
            parent = await asyncio.to_thread(self.journal.get, "nwd_roots", key)
            if not parent:
                root_case = {
                    "case_id": "root:" + key,
                    "target_ticker": None,
                    "service_tier": service_tier,
                }
                req = self.request(root_case).model_copy(
                    update=dict(
                        task_phase="w3_template",
                        attempt_id="root",
                        cutoff_at=datetime.fromisoformat("2000-01-01T00:00:00+00:00"),
                        prompt=self.trade_prompt
                        + "\n仅装载指令，返回 NO_TRADE 和 reason=W3_TEMPLATE_READY。",
                        idempotency_key="nwd-root:" + key,
                    )
                )
                job = await self.worker.run(req)
                if job.status != "succeeded" or not job.thread_id:
                    raise RuntimeError("NWD_ROOT_FAILED:" + (job.error_message or job.status))
                await self.worker.register_template(job.job_id)
                parent = job.thread_id
                await asyncio.to_thread(self.journal.set, "nwd_roots", key, parent)
        return parent

    async def w3(self, case, before_dispatch):
        parent = await self.warm(case["service_tier"])
        run = "nwd-" + case["case_id"].split(":")[-1]
        # Prepare/Fork keeps the child with its owning capsule. The older /threads/fork
        # helper retains an active writer and cannot hand its child to a Trade capsule.
        fork = await self.worker.prepare_thread(
            W3PrepareRequest(
                operation_key="w3-fork:" + case["case_id"],
                record_id=case["case_id"],
                source_case_id=case["case_id"],
                parent_thread_id=parent,
                run_id=run,
                attempt_id="trade",
                phase="trade_decision",
                research_pack_id="",
                reference_pack_id="",
                case_overlay_sha="",
                cutoff_at=case["created_at"],
                execution_lane="background",
                profile={
                    "ticker": case["target_ticker"],
                    "model": "gpt-6.2-sol",
                    "effort": "high",
                    "data_mcp_enabled": "false",
                    "research_assets_mcp_enabled": "false",
                    "w3_harness_profile": "w3-lean-v2",
                    "w3_entry_version": "w3-entry-v6",
                    "web_search_mode": "live",
                    "timeout_seconds": "120",
                },
            )
        )
        if not await before_dispatch():
            return None, None
        payload = dict(
            ticker=case["target_ticker"],
            cutoff_at=case["created_at"],
            message=case["message"],
            publication=case["publication"],
            w1=None,
            w2=None,
            alignment=None,
            contexts=[],
            pins=[],
            recent_trade=[],
            intent_horizon=case["horizon"],
        )
        req = self.request(case).model_copy(
            update=dict(
                thread_id=fork["thread_id"],
                prompt=json.dumps(payload, ensure_ascii=False),
                idempotency_key=case["case_id"] + ":trade",
                w3_time_awareness=W3TimeAwarenessContext(
                    case_id=case["case_id"], started_at_utc=case["created_at"]
                ),
                dispatch_not_after=datetime.fromisoformat(case["publication"]["lower"])
                + timedelta(seconds=case.get("freshness_seconds", 60)),
            )
        )
        job = await self.worker.run(req)
        if job.status != "succeeded":
            raise RuntimeError("NWD_TRADE_" + job.status.upper() + ":" + (job.error_message or ""))
        result = W3DirectionDecision.model_validate_json(job.final_response)
        receipt = dict(
            job_id=job.job_id,
            thread_id=job.thread_id,
            telemetry=job.telemetry.model_dump(mode="json") if job.telemetry else None,
        )
        return result.model_dump(), receipt

    def close(self):
        self.w4_executor.shutdown(wait=False, cancel_futures=True)
        if self.responses is not None:
            self.responses.close()
