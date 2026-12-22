"""Thin, injectable adapter over the official Codex SDK."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from openai_codex import ApprovalMode, AsyncCodex, CodexConfig, Sandbox
from openai_codex.types import ReasoningEffort, ReasoningSummary

from doxagent.codex_runtime.models import codex_execution_model
from doxagent.codex_runtime.schema import (
    CodexD2Node,
    CodexD3Node,
    CodexMonitoringO4Node,
    CodexPersistentRuntimeNode,
)
from doxagent.codex_worker.schema import WorkerRunRequest, WorkerTurnTelemetry
from doxagent.codex_worker.telemetry import project_turn_telemetry
from doxagent.codex_worker.time_awareness import W3TimeControl, configured_codex
from doxagent.codex_worker.turn_usage import read_turn_usage, rollout_path
from doxagent.codex_worker.w3_harness import PROFILE, PROFILES
from doxagent.mcp.data_names import GUIDE_TOOL_NAME, READ_TOOL_NAME
from doxagent.settings import DoxAgentSettings
from doxagent.w3_timing import measured


@dataclass(frozen=True)
class WorkerTurnResult:
    thread_id: str
    turn_id: str
    status: str
    final_response: str | None
    error_message: str | None = None
    telemetry: WorkerTurnTelemetry | None = None
    observation: dict[str, Any] | None = None
    execution_timing: dict[str, Any] | None = None


class TurnHandle(Protocol):
    async def run(self) -> WorkerTurnResult: ...
    async def interrupt(self) -> None: ...


class CodexExecutionRuntime(Protocol):
    async def start(self, request: WorkerRunRequest, cwd: Path) -> TurnHandle: ...


class _SdkTurnHandle:
    def __init__(
        self,
        *,
        thread_id: str,
        handle: Any,
        audit_path: Path | None = None,
        codex_home: Path | None = None,
        request: WorkerRunRequest | None = None,
        cwd: Path | None = None,
        time_control: W3TimeControl | None = None,
    ) -> None:
        self._thread_id = thread_id
        self.thread_id = thread_id
        self.turn_id = getattr(handle, "id", None)
        self._handle = handle
        self._audit_path = audit_path
        self._codex_home = codex_home
        self._probe_request = request
        self._probe_cwd = cwd
        self._turn_probe = None
        self._time_control = time_control

    async def _complete_usage(self, telemetry: WorkerTurnTelemetry, turn_id: str) -> None:
        if self._codex_home is None:
            return
        # Native persistence can finish just after the completion notification.
        for attempt in range(3):
            try:
                path = await asyncio.to_thread(rollout_path, self._codex_home, self._thread_id)
                if path is not None:
                    usage, complete = await asyncio.to_thread(
                        read_turn_usage, path, self._thread_id, turn_id,
                        self._audit_path.with_name('response_usage.json')
                        if self._audit_path is not None and self._probe_request is not None
                        and getattr(self._probe_request, 'w3_entry_version', None) == 'w3-entry-v6' else None,
                    )
                    if usage is not None:
                        telemetry.usage = type(telemetry.usage)(**usage)
                        telemetry.observed_usage = usage
                        telemetry.usage_source = "native_turn_receipts_v1"
                        telemetry.usage_complete = complete
                        if complete:
                            return
            except (OSError, ValueError, sqlite3.Error):
                # Accounting must not fail or retry a business turn.
                pass
            if attempt < 2:
                await asyncio.sleep(0.1)

    async def run(self) -> WorkerTurnResult:
        try:
            return await self._run()
        finally:
            if self._time_control is not None:
                await asyncio.to_thread(self._time_control.clear)

    async def _run(self) -> WorkerTurnResult:
        if self._audit_path is not None and hasattr(self._handle, "stream"):
            from doxagent.codex_worker.w3_turn_probe import TurnProbe

            try:
                if self._probe_cwd is not None:
                    self._turn_probe = await asyncio.to_thread(
                        TurnProbe.create,
                        self._probe_cwd,
                        self._probe_request,
                        self.thread_id,
                        self.turn_id,
                    )
            except Exception:
                # Optional observation must never fail a business turn.
                self._turn_probe = None
            probe_status = "interrupted_or_stream_failed"
            observation = None
            try:
                result = await self._stream()
                probe_status = result.status
            finally:
                if self._turn_probe is not None:
                    observation = await asyncio.to_thread(
                        self._turn_probe.finish, self._codex_home, probe_status
                    )
            return replace(result, observation=observation)
        result = await self._handle.run()
        self.sdk_completed_monotonic = time.monotonic()
        self.sdk_completed_at = datetime.now(UTC).isoformat()
        self.model_completed_at = getattr(result, 'completed_at', None)
        error = getattr(result, "error", None)
        error_message = str(error) if error is not None else None
        status = getattr(result.status, "value", str(result.status))
        telemetry = None
        self.sdk_completed_result = WorkerTurnResult(
            thread_id=self._thread_id,
            turn_id=result.id,
            status=status,
            final_response=result.final_response,
            error_message=error_message,
        )
        callback = getattr(self, "sdk_completion_callback", None)
        if callback is not None:
            await callback(self.sdk_completed_result)
        if any(hasattr(result, name) for name in ("items", "usage", "duration_ms")):
            telemetry = project_turn_telemetry(
                items=getattr(result, "items", ()),
                usage=getattr(result, "usage", None),
                duration_ms=getattr(result, "duration_ms", None),
            )
            await self._complete_usage(telemetry, result.id)
        return WorkerTurnResult(
            thread_id=self._thread_id,
            turn_id=result.id,
            status=status,
            final_response=result.final_response,
            error_message=error_message,
            telemetry=telemetry,
        )

    async def _stream(self) -> WorkerTurnResult:
        from openai_codex.generated.v2_all import (
            AgentMessageThreadItem,
            ItemCompletedNotification,
            MessagePhase,
            ReasoningThreadItem,
            ThreadTokenUsageUpdatedNotification,
            TurnCompletedNotification,
        )

        assert self._audit_path is not None
        self._audit_path.parent.mkdir(parents=True, exist_ok=True)
        summary = WorkerTurnTelemetry()
        usage = None
        completed = None
        final = fallback = None
        sequence = 0
        summary_ids = set()
        summary_chars = 0
        cache_response_ids = set()
        # Tool telemetry stays separate from the bounded public summary sidecar.
        with self._audit_path.open("a", encoding="utf-8") as audit:
            async for notification in self._handle.stream():
                payload = notification.payload
                if (os.environ.get("DOXAGENT_W3_CACHE_DIAGNOSTICS") == "1"
                        and self._probe_request is not None
                        and getattr(self._probe_request, "w3_harness_profile", None) in PROFILES
                        and self._probe_request.task_phase == "trade_decision"
                        and getattr(notification, "method", None) == "rawResponse/completed"
                        and len(cache_response_ids) < 2):
                    try:
                        from .w3_harness import cache_attribution_record
                        record = cache_attribution_record(getattr(payload, "params", None))
                        if record and record["response_id"] not in cache_response_ids:
                            cache_response_ids.add(record["response_id"])
                            with self._audit_path.with_name("cache_attribution.jsonl").open("a", encoding="utf-8") as cache:
                                cache.write(json.dumps(record, ensure_ascii=False) + "\n")
                    except (OSError, ValueError, TypeError, AttributeError):
                        pass  # Diagnostic availability must never retry/fail a business turn.
                if self._turn_probe is not None:
                    try:
                        self._turn_probe.observe(payload)
                    except Exception:
                        pass
                if (
                    isinstance(payload, ItemCompletedNotification)
                    and payload.turn_id == self.turn_id
                ):
                    item = payload.item.root
                    if (isinstance(item, ReasoningThreadItem) and item.id not in summary_ids
                            and len(summary_ids) < 128 and self._probe_request is not None
                            and getattr(self._probe_request, 'w3_entry_version', None) == 'w3-entry-v6'):
                        # Only the public SDK summary, never reasoning content/encrypted data.
                        text = '\n\n'.join(item.summary or [])
                        visible = text[:max(0, 65536 - summary_chars)]
                        summary_ids.add(item.id)
                        summary_chars += len(visible)
                        try:
                            record = dict(thread_id=self.thread_id, turn_id=self.turn_id,
                                          item_id=item.id, summary=visible,
                                          truncated=len(visible) < len(text))
                            with self._audit_path.with_name('reasoning_summary.jsonl').open(
                                'a', encoding='utf-8'
                            ) as saved:
                                saved.write(json.dumps(record, ensure_ascii=False) + '\n')
                        except OSError:
                            pass
                    if isinstance(item, AgentMessageThreadItem):
                        if item.phase == MessagePhase.final_answer:
                            final = item.text
                        elif item.phase is None:
                            fallback = item.text
                    projected = project_turn_telemetry(
                        items=[payload.item], usage=None, duration_ms=None
                    )
                    for event in projected.events:
                        event.sequence = sequence
                        sequence += 1
                        audit.write(
                            json.dumps(event.model_dump(mode="json"), ensure_ascii=False) + "\n"
                        )
                    audit.flush()
                    for field in (
                        "mcp_call_count",
                        "command_call_count",
                        "subagent_call_count",
                        "file_change_count",
                    ):
                        setattr(summary, field, getattr(summary, field) + getattr(projected, field))
                    summary.events = (summary.events + projected.events)[-256:]
                    summary.failures = (summary.failures + projected.failures)[-64:]
                    summary.slowest_steps = sorted(
                        summary.slowest_steps + projected.slowest_steps,
                        key=lambda e: e.duration_ms or 0,
                        reverse=True,
                    )[:5]
                elif (
                    isinstance(payload, ThreadTokenUsageUpdatedNotification)
                    and payload.turn_id == self.turn_id
                ):
                    usage = payload.token_usage
                elif (
                    isinstance(payload, TurnCompletedNotification)
                    and payload.turn.id == self.turn_id
                ):
                    completed = payload.turn
                    self.sdk_completed_monotonic = time.monotonic()
                    self.sdk_completed_at = datetime.now(UTC).isoformat()
                    self.model_completed_at = getattr(completed, 'completed_at', None)
                    self.sdk_completed_result = WorkerTurnResult(
                        self.thread_id,
                        completed.id,
                        completed.status.value,
                        final if final is not None else fallback,
                        str(completed.error) if completed.error else None,
                        summary,
                    )
                    callback = getattr(self, "sdk_completion_callback", None)
                    if callback is not None:
                        await callback(self.sdk_completed_result)
        if completed is None:
            raise RuntimeError("turn completed event not received")
        projected = project_turn_telemetry(items=(), usage=usage, duration_ms=completed.duration_ms)
        summary.usage = projected.usage
        summary.observed_usage = projected.observed_usage
        summary.sdk_duration_ms = projected.sdk_duration_ms
        await self._complete_usage(summary, completed.id)
        return WorkerTurnResult(
            self.thread_id,
            completed.id,
            completed.status.value,
            final if final is not None else fallback,
            str(completed.error) if completed.error else None,
            summary,
        )

    async def interrupt(self) -> None:
        await self._handle.interrupt()


class OpenAICodexRuntime:
    """Runs one turn in a run-scoped cwd with approvals disabled."""

    def __init__(
        self,
        *,
        config: CodexConfig | None = None,
        capability_secret: str | None = None,
        container_isolated: bool | None = None,
        settings: DoxAgentSettings | None = None,
        reasoning_summary: str | None = None,
        preserve_requested_model: bool = False,
        sandbox_override: Sandbox | None = None,
        w3_service_tier: str | None = None,
    ) -> None:
        if w3_service_tier not in {None, "default", "fast"}:
            raise ValueError("unsupported W3 service tier")
        self._w3_service_tier = w3_service_tier
        self._settings = settings or DoxAgentSettings()
        self._time_control = W3TimeControl(
            configured_codex(config, self._settings),
            enabled=self._settings.w3_time_awareness_enabled,
        )
        self._config = self._time_control.config
        self._client = AsyncCodex(self._config)
        self._codex_home = Path(
            ((config.env or {}).get("CODEX_HOME") if config else None)
            or os.environ.get("CODEX_HOME")
            or Path.home() / ".codex"
        )
        self.receipt_callback: Any = None
        self._reasoning_summary = reasoning_summary
        self._preserve_requested_model = preserve_requested_model
        self._sandbox_override = sandbox_override

        secret = capability_secret or self._settings.codex_capability_secret
        if not secret:
            raise ValueError("Codex worker Data MCP requires a capability secret")
        import hmac

        self._w3_mcp_token = hmac.new(
            secret.encode(), b"w3-research-http-v2", hashlib.sha256
        ).hexdigest()
        self._data_capabilities = None
        self._capability_secret = secret
        self._o4_capabilities = None
        self._data_policy = None
        self._data_contracts = None
        self._contract_node = None
        self._prepared_thread = None
        self._resident_thread = None
        self._container_isolated = (
            container_isolated
            if container_isolated is not None
            else os.environ.get("DOXAGENT_CODEX_CONTAINER_ISOLATION", "").lower() == "true"
        )

    async def initialize(self) -> None:
        """Start and initialize the real app-server, without a model turn."""
        await measured("sdk.initialize", self._client.__aenter__())

    async def probe(self) -> dict[str, object]:
        """Read account/model readiness without returning identity or secrets."""

        account_response = await self._client.account()
        model_response = await self._client.models(include_hidden=False)
        account = getattr(account_response, "account", None)
        account = getattr(account, "root", account)
        models = getattr(model_response, "data", [])
        return {
            "authenticated": account is not None,
            "account_type": getattr(account, "type", None),
            "plan_type": getattr(getattr(account, "plan_type", None), "value", None),
            "models": [getattr(model, "id", None) for model in models],
        }

    async def close(self) -> None:
        try:
            await self._client.close()
        finally:
            self._time_control.close()

    async def start(self, request: WorkerRunRequest, cwd: Path) -> TurnHandle:
        try:
            return await self._start(request, cwd)
        except BaseException:
            self._time_control.clear()
            raise

    async def prepare_fork(
        self, request: WorkerRunRequest, cwd: Path, parent_thread_id: str
    ) -> str:
        try:
            return await self._start(request, cwd, prepare_parent=parent_thread_id)
        except BaseException:
            await asyncio.wait_for(self._client.close(), 5)
            self._client = AsyncCodex(self._config)
            self._prepared_thread = None
            raise

    async def prepare_resume(self, request: WorkerRunRequest, cwd: Path) -> str:
        if not request.thread_id:
            raise ValueError("prepared Resume requires the recovered child identity")
        return await self._start(request, cwd, prepare_existing=True)

    async def _start(
        self, request: WorkerRunRequest, cwd: Path, *, prepare_parent=None, prepare_existing=False
    ):
        requested_model = request.model
        execution_model = (
            request.model or self._settings.codex_model
            if self._preserve_requested_model
            or (
                request.node == CodexPersistentRuntimeNode.W3
                and request.model in {"gpt-6-sol", "gpt-6-luna"}
            )
            else codex_execution_model(
                request.model or self._settings.codex_model, request.model_provider
            )
        )
        # Resolve at execution, keeping the original request hash and durable
        # idempotency key valid for already frozen or queued requests.
        _write_atomic_text(
            cwd / "attempts" / request.attempt_id / "audit" / "model_selection.json",
            json.dumps(
                {
                    "requested_model": requested_model,
                    "execution_model": execution_model,
                    "provider": request.model_provider,
                    "effort": request.effort,
                },
                indent=2,
            ),
        )
        request = request.model_copy(update={"model": execution_model})
        if request.o4_operations_enabled and not self._container_isolated:
            raise ValueError("O4 operational turns require DOXAGENT_CODEX_CONTAINER_ISOLATION=true")
        # Docker supplies the outer isolation boundary. Nested bubblewrap cannot create
        # a user namespace under the hardened container security profile.
        sandbox = self._sandbox_override or (
            Sandbox.full_access
            if self._container_isolated
            else (Sandbox.read_only if request.read_only else Sandbox.workspace_write)
        )
        control_root = (cwd.parent / ".control" / request.run_id / request.attempt_id).resolve()
        control_root.mkdir(parents=True, exist_ok=True)
        multi_agent_enabled = (
            request.allow_subagents
            and request.max_subagents > 0
            and request.node != CodexD2Node.O1_OPEN_DISCOVERY
        )
        sdk_config: dict[str, Any] = {
            "features.multi_agent": multi_agent_enabled,
            **({"experimental_inherit_fork_cache_affinity": True}
               if request.w3_entry_version == "w3-entry-v6" else {}),
            "agents.max_threads": max(1, request.max_subagents),
            "agents.max_depth": 1,
            "web_search": "live",
            "mcp_servers.source_capture.command": sys.executable,
            "mcp_servers.source_capture.args": [
                "-m",
                "doxagent.mcp.source_capture_server",
            ],
            "mcp_servers.source_capture.cwd": str(cwd),
            "mcp_servers.source_capture.env.DOXAGENT_CODEX_RUN_ID": request.run_id,
            "mcp_servers.source_capture.env.DOXAGENT_CODEX_ATTEMPT_ID": request.attempt_id,
            "mcp_servers.source_capture.env.DOXAGENT_OBSERVATION_CONTROL_ROOT": str(control_root),
            "mcp_servers.source_capture.enabled_tools": ["capture_source"],
            "mcp_servers.source_capture.tools.capture_source.approval_mode": "approve",
            "mcp_servers.source_capture.required": False,
            "mcp_servers.source_capture.enabled": True,
            "mcp_servers.source_capture.startup_timeout_sec": 10,
            "mcp_servers.source_capture.tool_timeout_sec": 30,
        }
        turn_service_tier = None
        if request.node == CodexPersistentRuntimeNode.W3:
            # Operations is standard-tier even when resuming a Fast Trade thread.
            luna_fast = execution_model in {"gpt-6-luna", "gpt-6.2-sol"} and request.task_phase != "post_decision_operations"
            tier_override = request.w3_service_tier or self._w3_service_tier
            if tier_override is not None and request.task_phase != "post_decision_operations":
                luna_fast = tier_override == "fast"
            if luna_fast and execution_model not in {"gpt-6-luna", "gpt-6.2-sol"}:
                raise ValueError("W3 Fast requires a supported Luna/Sol model")
            tier = "fast" if luna_fast else "default"
            if request.w3_entry_version == "w3-entry-v6" and execution_model in {"gpt-6-luna", "gpt-6.2-sol"}:
                # Retain one resident configuration. The server applies the
                # actual speed to each newly started turn independently.
                # fast_mode enables that resident capability; default turns
                # stay standard-speed, including ordinary lightweight Sol.
                # 0.172 per-turn overrides are catalog IDs; legacy 'fast' is
                # filtered out by ModelInfo.service_tier_for_request (priority is canonical).
                turn_service_tier = 'priority' if tier == 'fast' else tier
                sdk_config["service_tier"] = "default"
                sdk_config["features.fast_mode"] = True
            else:
                sdk_config["service_tier"] = tier
                sdk_config["features.fast_mode"] = luna_fast
        if request.node in {
            CodexD3Node.O3_DISCOVERY,
            CodexD3Node.O3_PLANNING,
            CodexD3Node.O3_BUILD,
            CodexD3Node.O3_INTEGRATION,
            CodexD3Node.O3_MAINTAIN,
        }:
            # Refresh each D3 request, including maintenance and read-only audits.
            # GLOBAL coordinates Planning/Integration; research owners keep their
            # own grants, and an audit must never inherit a preceding grant.
            sdk_config.update(
                {
                    "mcp_servers.data.command": sys.executable,
                    "mcp_servers.data.args": ["-m", "doxagent.mcp.data_server"],
                    "mcp_servers.data.cwd": str(cwd),
                    "mcp_servers.data.required": False,
                    "mcp_servers.data.enabled": request.data_mcp_enabled,
                }
            )

        if isinstance(request.node, CodexD2Node):
            sdk_config.update(
                {
                    "mcp_servers.d2_discovery.command": sys.executable,
                    "mcp_servers.d2_discovery.args": [
                        "-m",
                        "doxagent.workflows.codex_document2.discovery_checkpoint",
                    ],
                    "mcp_servers.d2_discovery.cwd": str(cwd),
                    "mcp_servers.d2_discovery.env.DOXAGENT_CODEX_RUN_ID": request.run_id,
                    "mcp_servers.d2_discovery.env.DOXAGENT_CODEX_ATTEMPT_ID": request.attempt_id,
                    "mcp_servers.d2_discovery.enabled_tools": ["commit_open_discovery_scan"],
                    "mcp_servers.d2_discovery.tools."
                    "commit_open_discovery_scan.approval_mode": "approve",
                    "mcp_servers.d2_discovery.required": False,
                    "mcp_servers.d2_discovery.enabled": (
                        request.node == CodexD2Node.O1_OPEN_DISCOVERY
                    ),
                    "mcp_servers.d2_discovery.startup_timeout_sec": 10,
                    "mcp_servers.d2_discovery.tool_timeout_sec": 30,
                }
            )

        if request.data_mcp_enabled:
            from doxagent.data_runtime.contracts import build_data_tool_contracts
            from doxagent.data_runtime.policy import DataCapabilityCodec, DataToolPolicyRegistry
            if self._data_capabilities is None:
                self._data_capabilities = DataCapabilityCodec(self._capability_secret)
                self._data_policy = DataToolPolicyRegistry()
            contract_node = "w3" if request.node == CodexPersistentRuntimeNode.W3 else "default"
            allowed_data_tools = self._data_policy.allowed_tools(request.node, request.agent_role)
            # O2 with no grants only exposes GUIDE and READ, neither needs a
            # second full registry in the parent. The MCP server owns its catalog.
            if self._contract_node != contract_node and (
                allowed_data_tools or str(request.node) != "event_library_o2_maintain"
            ):
                if contract_node == "w3":
                    from doxagent.tools.w3_factory import w3_tool_registry as factory
                else:
                    from doxagent.tools.factory import default_real_tool_registry as factory
                self._data_contracts = build_data_tool_contracts(factory(self._settings))
                self._contract_node = contract_node
            sdk_config["mcp_servers.data.enabled"] = True
            capability = self._data_capabilities.issue(
                workflow_version=request.workflow_version,
                research_lane=request.research_lane,
                run_id=request.run_id,
                node_id=request.node,
                node_attempt_id=request.attempt_id,
                agent_role=request.agent_role,
                ticker=request.ticker,
                cutoff_at=request.cutoff_at,
                enabled_tool_ids=allowed_data_tools,
                ttl_seconds=request.timeout_seconds + 300,
            )
            if request.node == CodexPersistentRuntimeNode.W3:
                scope_file = control_root.parent / "w3-data-scope.json"
                _write_atomic_text(scope_file, json.dumps({"capability": capability}))
                sdk_config["mcp_servers.data.env.DOXAGENT_DATA_MCP_SCOPE_FILE"] = str(scope_file)
            enabled_mcp_tools = [GUIDE_TOOL_NAME, READ_TOOL_NAME]
            enabled_mcp_tools.extend(
                contract.mcp_name
                for tool_id in sorted(allowed_data_tools)
                if (contract := self._data_contracts.get(tool_id)) is not None and contract.exposed
            )
            sdk_config.update(
                {
                    "mcp_servers.data.command": sys.executable,
                    "mcp_servers.data.args": ["-m", "doxagent.mcp.data_server"],
                    "mcp_servers.data.cwd": str(cwd),
                    "mcp_servers.data.env.DOXAGENT_DATA_MCP_CAPABILITY": capability,
                    "mcp_servers.data.env.DOXAGENT_DATA_MCP_PUBLIC_KEY": (
                        self._data_capabilities.public_key
                    ),
                    "mcp_servers.data.env.DOXAGENT_OBSERVATION_CONTROL_ROOT": str(control_root),
                    "mcp_servers.data.env.IBKR_TWS_ENABLED": str(
                        self._settings.ibkr_tws_enabled
                    ).lower(),
                    "mcp_servers.data.env.IBKR_DATA_SOURCES_JSON": self._settings.ibkr_data_sources_json,
                    "mcp_servers.data.env.IBKR_TWS_HOST": self._settings.ibkr_tws_host,
                    "mcp_servers.data.env.IBKR_TWS_PORT": str(self._settings.ibkr_tws_port),
                    "mcp_servers.data.env.IBKR_TWS_CLIENT_ID": str(
                        self._settings.ibkr_tws_client_id
                    ),
                    "mcp_servers.data.env.IBKR_TWS_TIMEOUT_SECONDS": str(
                        self._settings.ibkr_tws_timeout_seconds
                    ),
                    "mcp_servers.data.env.IBKR_TWS_MARKET_DATA_TYPE": str(
                        self._settings.ibkr_tws_market_data_type
                    ),
                    "mcp_servers.data.enabled_tools": enabled_mcp_tools,
                    "mcp_servers.data.required": not isinstance(request.node, CodexD2Node),
                    # Preserve recovered maintenance cold starts and the deployed W3 budget.
                    "mcp_servers.data.startup_timeout_sec": (
                        90
                        if request.node == CodexPersistentRuntimeNode.W3
                        else 60
                        if isinstance(request.node, CodexD3Node)
                        or str(request.node) == "event_library_o2_maintain"
                        else 20
                    ),
                    "mcp_servers.data.tool_timeout_sec": 120,
                }
            )
        if request.o4_operations_enabled:
            from doxagent.workflows.codex_monitoring_o4.capability import (
                ALL_O4_TOOLS,
                TOOLS_BY_NODE,
                O4OperationCapabilityCodec,
            )

            if self._o4_capabilities is None:
                self._o4_capabilities = O4OperationCapabilityCodec(self._capability_secret)
            sdk_config["mcp_servers.o4_operations.enabled"] = True
            if not isinstance(request.node, CodexMonitoringO4Node):
                raise ValueError("O4 operations are available only to O4 workflow nodes")
            allowed_o4_tools = TOOLS_BY_NODE.get(request.node)
            if allowed_o4_tools is None:
                raise ValueError("O4 operations are available only to O4 workflow nodes")
            capability = self._o4_capabilities.issue(
                run_id=request.run_id,
                request_id=request.attempt_id,
                ticker=request.ticker,
                node=request.node,
                enabled_tool_ids=allowed_o4_tools,
                initialization_id=request.initialization_id,
                ttl_seconds=request.timeout_seconds + 300,
            )
            # Keep one controller-owned capability file for the ticker thread.
            # A persistent Codex thread may keep its MCP subprocess alive when
            # thread_resume changes config; the server rereads this file on
            # every list/call and therefore observes the new node capability.
            o4_capability_file = control_root.parent / "o4_operations_capability.token"
            _write_atomic_text(o4_capability_file, capability)
            sdk_config.update(
                {
                    "mcp_servers.o4_operations.command": sys.executable,
                    "mcp_servers.o4_operations.args": [
                        "-m",
                        "doxagent.mcp.o4_operations_server",
                    ],
                    "mcp_servers.o4_operations.cwd": str(cwd),
                    "mcp_servers.o4_operations.env.DOXAGENT_O4_OPERATIONS_CAPABILITY": capability,
                    "mcp_servers.o4_operations.env.DOXAGENT_O4_OPERATIONS_CAPABILITY_FILE": str(
                        o4_capability_file
                    ),
                    "mcp_servers.o4_operations.env.DOXAGENT_O4_OPERATIONS_PUBLIC_KEY": (
                        self._o4_capabilities.public_key
                    ),
                    "mcp_servers.o4_operations.env.DOXAGENT_MESSAGE_BUS_V2_ENABLED": str(
                        self._settings.message_bus_v2_enabled
                    ).lower(),
                    "mcp_servers.o4_operations.env.DOXAGENT_MESSAGE_BUS_V2_SQLITE_PATH": (
                        self._settings.message_bus_v2_sqlite_path
                    ),
                    "mcp_servers.o4_operations.env.DOXAGENT_MESSAGE_BUS_V2_ADAPTER_ROOT": (
                        self._settings.message_bus_v2_adapter_root
                    ),
                    "mcp_servers.o4_operations.env.DOXAGENT_CRAWLER_PLANE_ROOT": (
                        self._settings.crawler_plane_root
                    ),
                    "mcp_servers.o4_operations.env.DOXAGENT_CRAWLER_PLANE_SQLITE_PATH": (
                        self._settings.crawler_plane_sqlite_path
                    ),
                    "mcp_servers.o4_operations.enabled_tools": [
                        tool_id.replace(".", "_") for tool_id in sorted(ALL_O4_TOOLS)
                    ],
                    "mcp_servers.o4_operations.required": True,
                    "mcp_servers.o4_operations.startup_timeout_sec": 20,
                    "mcp_servers.o4_operations.tool_timeout_sec": 7_200,
                }
            )
        for server in ("data", "source_capture", "o4_operations", "d2_discovery"):
            if (
                request.read_only
                and (
                    not request.data_mcp_enabled
                    or (request.node == CodexPersistentRuntimeNode.W3 and server != "data")
                )
                and f"mcp_servers.{server}.command" in sdk_config
            ):
                sdk_config[f"mcp_servers.{server}.enabled"] = False
            if f"mcp_servers.{server}.command" in sdk_config:
                for name in ("DOXAGENT_CAPSULE_ID", "DOXAGENT_MCP_BUDGET_ROOT"):
                    if os.environ.get(name):
                        sdk_config[f"mcp_servers.{server}.env.{name}"] = os.environ[name]
        if request.web_search_mode is not None:
            sdk_config["web_search"] = request.web_search_mode
        elif request.read_only and not request.data_mcp_enabled:
            sdk_config["web_search"] = "disabled"
        if (str(request.node) == 'persistent_runtime_w3' and request.task_phase == 'w3_template'
                and (cwd / 'trade.md').is_file()):
            # The complete business prompt is supplied explicitly, once. Do not
            # discover an unrelated parent/project AGENTS file for this layout.
            sdk_config['project_doc_max_bytes'] = 0
        if request.research_assets_mcp_enabled:
            if request.task_phase != "w3_template":
                # Fork/Resume inherits the mother's AGENTS and Skill. Changing
                # cwd must not auto-inject the same project contract again.
                sdk_config["project_doc_max_bytes"] = 0
            for disabled in ("data", "source_capture", "o4_operations", "d2_discovery"):
                prefix = f"mcp_servers.{disabled}."
                # Disabled stdio descriptors must not smuggle attempt-specific
                # env/control paths back into the stable resident fingerprint.
                sdk_config = {k: v for k, v in sdk_config.items() if not k.startswith(prefix)}
                # Codex validates the transport even for disabled entries. An
                # enabled=false-only table cannot deserialize on a clean home.
                sdk_config[prefix + "command"] = sys.executable
                module = (
                    "doxagent.workflows.codex_document2.discovery_checkpoint"
                    if disabled == "d2_discovery"
                    else f"doxagent.mcp.{disabled}_server"
                )
                sdk_config[prefix + "args"] = ["-m", module]
                sdk_config[prefix + "enabled"] = False
            sdk_config.update(
                {
                    "mcp_servers.w3_research.url": self._settings.w3_research_mcp_url,
                    "mcp_servers.w3_research.http_headers.Authorization": "Bearer "
                    + (hmac.new(self._capability_secret.encode(), b'w3-research-d1-d2-v1', hashlib.sha256).hexdigest() if request.w3_entry_version == 'w3-entry-v6' else self._w3_mcp_token),
                    "mcp_servers.w3_research.http_headers.X-W3-Capsule": os.environ.get(
                        "DOXAGENT_CAPSULE_ID", "local"
                    ),
                    "mcp_servers.w3_research.required": True,
                    "mcp_servers.w3_research.enabled": True,
                    "mcp_servers.w3_research.enabled_tools": [
                        "catalog",
                        "search",
                        "read",
                    ] + (["market_view"] if self._settings.w3_market_enabled else []),
                    "tool_output_token_limit": 8192,
                }
            )
            for tool in (["catalog", "search", "read"] + (["market_view"] if self._settings.w3_market_enabled else [])):
                sdk_config[f"mcp_servers.w3_research.tools.{tool}.approval_mode"] = "approve"
                sdk_config[f"mcp_servers.w3_research.tools.{tool}.output_token_limit"] = 8192
        if request.w3_harness_profile in PROFILES:
            from .w3_harness import CONFIG, require_native
            if request.node != CodexPersistentRuntimeNode.W3:
                raise ValueError("W3 harness profile is restricted to W3")
            require_native(self._config.codex_bin, request.w3_harness_profile)
            sdk_config.update(CONFIG)
            sdk_config["experimental_w3_business_guidance_v2"] = request.w3_harness_profile == PROFILE
        if request.model_provider == 'dox_openrouter_fast':
            # This resident belongs exclusively to DeepSeek; ordinary clients/configs stay unchanged.
            manifest = Path(self._config.codex_bin).with_name('manifest.json') if self._config.codex_bin else None
            if manifest is None or not json.loads(manifest.read_text()).get('fast_lane_openrouter_v1'):
                raise RuntimeError('Fast Lane requires the paired OpenRouter transport capability')
            sdk_config.update({
                'model_catalog_json': str(Path(__file__).with_name('deepseek_model.json').resolve()),
                'model_providers.dox_openrouter_fast.name': 'DoxAgent OpenRouter BaseTen Fast',
                'model_providers.dox_openrouter_fast.base_url': 'https://openrouter.ai/api/v1',
                'model_providers.dox_openrouter_fast.env_key': 'OPENROUTER_API_KEY',
                'model_providers.dox_openrouter_fast.wire_api': 'responses',
                'model_providers.dox_openrouter_fast.request_max_retries': 0,
                'model_providers.dox_openrouter_fast.stream_max_retries': 0,
                'model_providers.dox_openrouter_fast.supports_websockets': False,
                'model_providers.dox_openrouter_fast.capabilities.external_web_access': True,
                'model_providers.dox_openrouter_fast.capabilities.remote_compaction': 'unsupported',
                'mcp_servers.w3_research.url': self._settings.w3_research_mcp_url,
                'mcp_servers.w3_research.enabled': False,
                'web_search': request.web_search_mode or 'live',
            })
        shared_w3_turn = request.w3_entry_version == "w3-entry-v6" and execution_model in {"gpt-6-luna", "gpt-6.2-sol"}
        scope = (
            str(cwd),
            None if request.w3_entry_version else request.attempt_id,
            None if request.w3_entry_version else request.cutoff_at.isoformat(),
            "gpt-6-luna" if shared_w3_turn else request.model,
            request.model_provider,
            "max" if shared_w3_turn else request.effort,
            request.data_mcp_enabled,
            request.web_search_mode,
            request.research_assets_mcp_enabled,
            request.w3_entry_version,
            request.w3_harness_profile,
            request.read_only,
            str(sandbox),
            json.dumps(sdk_config, sort_keys=True),
        )
        if prepare_parent is not None:
            thread = await measured(
                "sdk.thread_fork",
                self._client.thread_fork(
                    prepare_parent,
                    cwd=str(cwd),
                    model=request.model,
                    model_provider=request.model_provider,
                    sandbox=sandbox,
                    approval_mode=ApprovalMode.deny_all,
                    config=sdk_config,
                    include_turns=False,
                ),
            )
            self._prepared_thread = (thread, scope, sdk_config)
            self._resident_thread = (thread, scope, sdk_config)
            return thread.id
        prepared = self._prepared_thread
        if prepared and prepared[0].id == request.thread_id and prepared[1] == scope:
            thread, _, sdk_config = prepared
            self._prepared_thread = None
        elif (
            request.w3_entry_version
            and self._resident_thread
            and self._resident_thread[0].id == request.thread_id
            and self._resident_thread[1] == scope
        ):
            thread, _, sdk_config = self._resident_thread
        elif request.thread_id:
            thread = await measured(
                "sdk.thread_resume",
                self._client.thread_resume(
                    request.thread_id,
                    cwd=str(cwd),
                    model=request.model,
                    model_provider=request.model_provider,
                    sandbox=sandbox,
                    approval_mode=ApprovalMode.deny_all,
                    config=sdk_config,
                    # W3 and O2 consume only the ID. Excluding response history does
                    # not alter the stored conversation or the model's context.
                    **({'include_turns':False} if str(request.node) in {
                        'persistent_runtime_w3', 'event_library_o2_maintain'
                    } else {}),
                ),
            )
        else:
            thread = await measured(
                "sdk.thread_start",
                self._client.thread_start(
                    cwd=str(cwd),
                    model=request.model,
                    model_provider=request.model_provider,
                    sandbox=sandbox,
                    approval_mode=ApprovalMode.deny_all,
                    config=sdk_config,
                    base_instructions=(
                        (
                            "Work inside the current run workspace. For O4 operational "
                            "turns, direct "
                            "file writes are additionally allowed only below "
                            f"{self._settings.crawler_plane_root}/working; never write releases or "
                            "control-plane databases directly. "
                            if request.o4_operations_enabled
                            else "Work only inside the current run workspace and preserve "
                            "workspace "
                            "audit boundaries. "
                        )
                        + (
                            "Selection: the current turn contains the frozen business instructions "
                            "and candidate set. Return only the requested SelectionResult schema. "
                            if request.task_phase == "selection" else
                            "For W3, use the frozen business instructions supplied by the template. "
                            "The current user turn is the authoritative phase input. "
                            "Do not reread contracts/task/schema unless a real version or "
                            "input discrepancy requires it. "
                            if str(request.node) == 'persistent_runtime_w3'
                            else "Read the attempt-local AGENTS.md and task.json named "
                            "in the turn before acting, then follow their file paths. "
                        )
                        + "Use configured MCP tools only "
                        "within "
                        "their granted capability. "
                        f"Never spawn more than {request.max_subagents} subagents."
                    ),
                ),
            )
        if prepare_existing:
            self._prepared_thread = (thread, scope, sdk_config)
            self._resident_thread = (thread, scope, sdk_config)
            return thread.id
        if self.receipt_callback is not None:
            self.receipt_callback(thread.id, None)
        if request.w3_entry_version:
            self._resident_thread = (thread, scope, sdk_config)
        if self._time_control.path is not None:
            await asyncio.to_thread(self._time_control.write, request, thread.id)
        dispatched_monotonic = time.monotonic()
        dispatched_at = datetime.now(UTC).isoformat()
        if request.w3_entry_version:
            from doxagent.w3_timing import mark

            mark("sdk.turn_parameters", task_phase=request.task_phase,
                 turn_service_tier=turn_service_tier or sdk_config.get("service_tier"),
                 model=execution_model, effort=request.effort)
        if request.deadline_at and str(request.node) == "persistent_runtime_w3" and datetime.now(UTC) >= request.deadline_at:
            raise TimeoutError
        if request.dispatch_not_after is not None and datetime.now(UTC) > request.dispatch_not_after:
            raise TimeoutError('NWD_INPUT_EXPIRED_BEFORE_SEND')
        handle = await measured(
            "sdk.turn_start",
            thread.turn(
                request.prompt,
                cwd=str(cwd),
                **({"turn_service_tier": turn_service_tier} if turn_service_tier else {}),
                effort=ReasoningEffort(request.effort),
                model=request.model,
                sandbox=sandbox,
                approval_mode=ApprovalMode.deny_all,
                # The Codex structured-output API requires a top-level object.
                # Markdown-only C4 network-build keeps its string contract in the
                # workspace and validates the returned text in NodeRunner instead.
                **(
                    {"output_schema": request.output_schema}
                    if request.output_schema.get("type") == "object"
                    else {}
                ),
                **(
                    {"summary": ReasoningSummary(self._reasoning_summary)}
                    if self._reasoning_summary
                    else {}
                ),
            ),
        )
        await asyncio.sleep(0)
        if self.receipt_callback is not None:
            self.receipt_callback(thread.id, getattr(handle, "id", None))
        result_handle = _SdkTurnHandle(
            thread_id=thread.id,
            handle=handle,
            audit_path=cwd / "attempts" / request.attempt_id / "audit" / "sdk_loop.jsonl",
            codex_home=self._codex_home,
            request=request,
            cwd=cwd,
            time_control=self._time_control if self._time_control.path is not None else None,
        )
        result_handle.sdk_dispatched_monotonic = dispatched_monotonic
        result_handle.sdk_dispatched_at = dispatched_at
        result_handle.sdk_deadline = dispatched_monotonic + request.timeout_seconds
        return result_handle


def _write_atomic_text(path: Path, content: str) -> None:
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()
