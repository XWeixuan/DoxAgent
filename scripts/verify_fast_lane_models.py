"""Bounded, isolated real-model acceptance using existing Runtime and replay helpers.

The forwarding endpoint counts actual upstream inference attempts without
rewriting model, provider or tools. For this disposable test only, it adapts
Native WebSocket envelopes to HTTP/SSE and locally acknowledges non-generating
warm-up frames. This adds transport overhead; it is not a production service.
"""

import argparse
import asyncio
import json
import os
import re
import sys
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx


class BudgetForwarder:
    def __init__(self, root, limit, *, fake=False, model_delay=0):
        self.root, self.limit, self.lock = root, limit, threading.Lock()
        self.fake = fake
        self.rows = (
            json.loads((root / "requests.json").read_text(encoding="utf-8"))
            if (root / "requests.json").exists()
            else []
        )
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers.get("Upgrade", "").lower() == "websocket":
                    from scripts.verify_fast_lane_native import websocket_messages

                    for body in websocket_messages(self):
                        if body.get("type", "response.create") == "response.create":
                            self.forward(body, ws=True)
                    return
                if owner.fake:
                    data = b'{"models":[]}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                # Model discovery is read-only and must keep the real Sol capability catalog.
                target = "https://chatgpt.com/backend-api" + self.path.removeprefix("/openai")
                headers = {
                    k: v for k, v in self.headers.items() if k.lower() not in {"host", "connection"}
                }
                try:
                    response = httpx.get(target, headers=headers, timeout=20)
                    self.send_response(response.status_code)
                    self.send_header(
                        "Content-Type", response.headers.get("Content-Type", "application/json")
                    )
                    self.send_header("Content-Length", str(len(response.content)))
                    self.end_headers()
                    self.wfile.write(response.content)
                except httpx.HTTPError:
                    self.send_error(502, "isolated catalog transport unavailable")

            def do_POST(self):
                packet = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                if self.headers.get("Content-Encoding") == "zstd":
                    import zstandard

                    decoded = zstandard.decompress(packet, max_output_size=16 * 1024 * 1024)
                else:
                    decoded = packet
                self.forward(json.loads(decoded), packet=packet)

            def forward(self, body, packet=None, *, ws=False):
                from scripts.verify_fast_lane_native import Endpoint, websocket_send

                warm = ws and body.get("generate") is False
                if ws:
                    body = {k: v for k, v in body.items() if k not in {"type", "generate"}}
                    body["stream"] = True
                    packet = json.dumps(body).encode()
                route = "openrouter" if self.path.startswith("/openrouter/") else "openai"
                target = (
                    "https://openrouter.ai/api/v1" + self.path.removeprefix("/openrouter")
                    if route == "openrouter"
                    else "https://chatgpt.com/backend-api" + self.path.removeprefix("/openai")
                )
                inference = self.path.split("?")[0].endswith("/responses") and not warm
                with owner.lock:
                    if inference and not owner.fake and owner.model_count >= owner.limit:
                        if ws:
                            websocket_send(
                                self,
                                dict(
                                    type="error",
                                    error=dict(
                                        message="isolated test request budget exhausted", code="429"
                                    ),
                                ),
                            )
                        else:
                            self.send_error(429, "isolated test request budget exhausted")
                        return
                    row = dict(
                        sequence=len(owner.rows) + 1,
                        model=body.get("model"),
                        route=route,
                        path=self.path,
                        counted_model_request=inference,
                        fake=owner.fake,
                        transport="websocket" if ws else "http",
                        thread_id=self.headers.get("thread-id"),
                        provider=body.get("provider"),
                        tools=[t.get("type") for t in body.get("tools", [])],
                        service_tier=body.get("service_tier"),
                        request_keys=list(body),
                        speed_parameters={
                            k: v for k, v in body.items() if "tier" in k or "speed" in k
                        },
                        sent_at=datetime.now(UTC).isoformat(),
                        started=time.monotonic(),
                        tool_events=[],
                    )
                    owner.rows.append(row)
                    owner.save()
                if warm:
                    Endpoint.respond(self, {**body, "generate": False}, ws=True, record=False)
                    return
                if owner.fake and not inference:
                    self.send_response(200)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
                    return
                if owner.fake:
                    Endpoint.respond(self, body, ws=ws, record=False)
                    row.update(
                        http_status=200,
                        response_status="completed",
                        elapsed_ms=(time.monotonic() - row["started"]) * 1000,
                    )
                    with owner.lock:
                        owner.save()
                    return
                headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower()
                    not in {
                        "host",
                        "connection",
                        "content-length",
                        "upgrade",
                        "sec-websocket-key",
                        "sec-websocket-version",
                        "sec-websocket-extensions",
                        "sec-websocket-protocol",
                    }
                }
                event = bytearray()
                try:
                    with httpx.Client(timeout=httpx.Timeout(300, connect=20)) as client:
                        with client.stream(
                            "POST", target, headers=headers, content=packet
                        ) as response:
                            row["http_status"] = response.status_code
                            if not ws:
                                self.send_response(response.status_code)
                                self.send_header(
                                    "Content-Type",
                                    response.headers.get("Content-Type", "text/event-stream"),
                                )
                                self.send_header("Connection", "close")
                                self.close_connection = True
                                self.end_headers()
                            for chunk in response.iter_bytes():
                                row.setdefault(
                                    "first_byte_ms", (time.monotonic() - row["started"]) * 1000
                                )
                                if not ws:
                                    self.wfile.write(chunk)
                                    self.wfile.flush()
                                event.extend(chunk)
                                while b"\n\n" in event:
                                    frame, _, rest = event.partition(b"\n\n")
                                    event = bytearray(rest)
                                    for line in frame.splitlines():
                                        if not line.startswith(b"data:"):
                                            continue
                                        try:
                                            value = json.loads(line[5:].strip())
                                        except ValueError:
                                            continue
                                        if ws:
                                            websocket_send(self, value)
                                        kind = value.get("type", "")
                                        item = value.get("item", {})
                                        if "search" in kind or "search" in item.get("type", ""):
                                            row["tool_events"].append(
                                                dict(
                                                    type=kind,
                                                    item={
                                                        k: item[k]
                                                        for k in (
                                                            "id",
                                                            "type",
                                                            "status",
                                                            "query",
                                                            "queries",
                                                        )
                                                        if k in item
                                                    },
                                                )
                                            )
                                        if kind in {
                                            "response.completed",
                                            "response.failed",
                                            "response.incomplete",
                                        }:
                                            terminal = value.get("response", {})
                                            row.update(
                                                response_id=terminal.get("id"),
                                                response_status=terminal.get("status"),
                                                usage=terminal.get("usage"),
                                                error=terminal.get("error"),
                                            )
                                            row["output_types"] = [
                                                x.get("type") for x in terminal.get("output", [])
                                            ]
                                            row["annotations"] = [
                                                {
                                                    k: a[k]
                                                    for k in ("type", "url", "title")
                                                    if k in a
                                                }
                                                for x in terminal.get("output", [])
                                                for c in x.get("content", [])
                                                for a in c.get("annotations", [])
                                            ]
                            if response.status_code >= 400:
                                row["error_body"] = event.decode(errors="replace")[:2000]
                                if ws:
                                    websocket_send(
                                        self,
                                        dict(
                                            type="error",
                                            error=dict(
                                                message=row["error_body"],
                                                code=str(response.status_code),
                                            ),
                                        ),
                                    )
                except Exception as exc:
                    row["transport_error"] = type(exc).__name__ + ": " + str(exc)
                finally:
                    row["elapsed_ms"] = (time.monotonic() - row["started"]) * 1000
                    with owner.lock:
                        owner.save()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)

        def answer(body):
            schema = body.get("text", {}).get("format", {}).get("schema", {})
            if "ready" in schema.get("properties", {}):
                return {"ready": True}
            texts = " ".join(
                c.get("text", "")
                for item in body.get("input", [])
                for c in item.get("content", [])
                if isinstance(c, dict)
            )
            phases = re.findall(r'"phase"\s*:\s*"([^"]+)"', texts)
            phase = phases[-1] if phases else ""
            if phase == "w3_template":
                schema = body.get("text", {}).get("format", {}).get("schema", {})
                if "ready" in schema.get("properties", {}):
                    return {"ready": True}
                return dict(
                    decision="NO_TRADE",
                    reason="W3_TEMPLATE_READY",
                    prior_expectation=None,
                    expectation_delta=None,
                )
            if phase == "post_decision_operations":
                return dict(pin_actions=[], watch_actions=[], delta_candidates=[])
            if body.get("generate") is not False and model_delay:
                time.sleep(model_delay)
            return dict(
                decision="SHORT",
                reason="Isolated deterministic Native endpoint result.",
                prior_expectation="Frozen baseline.",
                expectation_delta="Controlled native boundary.",
            )

        self.server.answer = answer
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    @property
    def model_count(self):
        return sum(
            bool(r.get("counted_model_request", r.get("model") is not None))
            and not r.get("fake", False)
            for r in self.rows
        )

    def save(self):
        (self.root / "requests.json").write_text(
            json.dumps(self.rows, ensure_ascii=False, indent=2)
        )

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def factory(root, forwarder, *, physical=False):
    from openai_codex import AsyncCodex

    from doxagent.codex_worker.schema import W3PrepareRequest
    from doxagent.w3_backtest.runner import local_worker

    worker, workspace = local_worker(root, time_awareness_enabled=True)

    async def acknowledge(job_id, release_resident=False):
        # Match the existing HTTP ACK route, which the embedded replay adapter
        # does not expose. This prevents a fixture-only resident leak.
        job = worker.manager.get(job_id)
        if release_resident and job and job.thread_id:
            await worker.manager._runtime.release_thread(job.thread_id)
        worker.manager.store.acknowledge(job_id)

    worker.acknowledge_job = acknowledge
    runtime = worker.manager._runtime.runtime
    config = replace(
        runtime._config,
        config_overrides=runtime._config.config_overrides
        + (
            "chatgpt_base_url=" + json.dumps(forwarder.url + "/openai"),
            "openai_base_url=" + json.dumps(forwarder.url + "/openai/codex"),
            "analytics.enabled=false",
            "feedback.enabled=false",
            "features.responses_websockets=false",
            "features.responses_websockets_v2=false",
        ),
    )
    runtime._config = config
    runtime._time_control.config = config
    runtime._client = AsyncCodex(config)
    worker.manager.thread_lifecycle.transport.config = config

    def redirected(function):
        async def invoke(*args, **kwargs):
            if kwargs.get("model_provider") == "dox_openrouter_fast":
                kwargs.setdefault("config", {})["model_providers.dox_openrouter_fast.base_url"] = (
                    forwarder.url + "/openrouter"
                )
            elif forwarder.fake and Path("/sol-catalog.json").is_file():
                kwargs.setdefault("config", {})["model_catalog_json"] = "/sol-catalog.json"
            return await function(*args, **kwargs)

        return invoke

    for method in ("thread_start", "thread_resume", "thread_fork"):
        setattr(runtime._client, method, redirected(getattr(runtime._client, method)))

    async def claim(request):
        # Existing replay helper hard-codes Research=true/Web=disabled. This
        # isolated projection uses the real branch profile, without changing production.
        configuration = worker.ready_configs[request["parent_thread_id"]]
        run_id = "w3-ready-replay-" + request["record_id"]
        worker.manager._workspaces.materialize_case(run_id, {}, configuration["instructions"])
        prepared = await worker.client.prepare_thread(
            W3PrepareRequest(
                operation_key="w3-fork:" + request["record_id"],
                record_id=request["record_id"],
                source_case_id=request["case_id"],
                parent_thread_id=request["parent_thread_id"],
                run_id=run_id,
                attempt_id="prepared",
                research_pack_id="",
                reference_pack_id="",
                case_overlay_sha="isolated",
                cutoff_at=datetime.now(UTC),
                capability_contract_version=configuration["w3_entry_version"],
                profile={
                    **request["profile"],
                    "ticker": "IVA",
                    "data_mcp_enabled": "false",
                    "research_assets_mcp_enabled": request["profile"].get(
                        "research_assets_mcp_enabled", "true"
                    ),
                    "w3_harness_profile": configuration.get("w3_harness_profile"),
                    "w3_entry_version": configuration["w3_entry_version"],
                    "web_search_mode": "live",
                },
            )
        )
        return {**prepared, "run_id": run_id}

    worker.claim_w3_ready = claim
    if physical:
        # Reuse the production capsules and READY implementation; no extra service.
        from doxagent.codex_worker.capsules import CapsuleRuntime

        capsule_runtime = CapsuleRuntime(worker.manager._workspaces.root)
        capsule_runtime.runtime = runtime  # Existing replay MCP helper's settings projection.
        worker.manager._runtime = capsule_runtime
        home = (config.env or {})["CODEX_HOME"]
        os.environ.update(
            CODEX_HOME=home,
            DOXAGENT_CODEX_CAPABILITY_SECRET="w3-local-replay-only-no-mcp-capabilities",
            DOXAGENT_CODEX_CONTAINER_ISOLATION="true",
            DOXAGENT_W3_TIME_AWARENESS_ENABLED="true",
            DOX_FAST_TEST_PROXY=forwarder.url,
            DOX_FAST_TEST_FAKE="1" if forwarder.fake else "0",
        )
        support = root.parent / "support"
        support.mkdir(exist_ok=True)
        # The disposable child imports this solely to redirect its unchanged SDK requests.
        (support / "sitecustomize.py").write_text("""import os
from openai_codex import AsyncCodex
for method in ('thread_start','thread_resume','thread_fork'):
 original=getattr(AsyncCodex,method)
 def wrap(function):
  async def invoke(self,*args,**kwargs):
   url=os.environ.get('DOX_FAST_TEST_PROXY')
   if url:
    config=kwargs.setdefault('config',{})
    config.update({'openai_base_url':url+'/openai/codex','chatgpt_base_url':url+'/openai',
      'analytics.enabled':False,'feedback.enabled':False})
    if kwargs.get('model_provider')=='dox_openrouter_fast':
     config['model_providers.dox_openrouter_fast.base_url']=url+'/openrouter'
    elif os.environ.get('DOX_FAST_TEST_FAKE')=='1':
     config['model_catalog_json']='/sol-catalog.json'
   return await function(self,*args,**kwargs)
  return invoke
 setattr(AsyncCodex,method,wrap(original))
""")
        os.environ["PYTHONPATH"] = str(support) + os.pathsep + os.environ.get("PYTHONPATH", "")
        original_close = worker.aclose

        async def close():
            maintenance = getattr(worker, "ready_maintenance", None)
            if maintenance:
                maintenance.cancel()
                await asyncio.gather(maintenance, return_exceptions=True)
            if hasattr(worker, "physical_slots"):
                await worker.physical_slots.close()
            await original_close()

        worker.aclose = close
    return worker, workspace


async def install_physical_ready(worker):
    from types import SimpleNamespace

    from doxagent.codex_worker.w3_ready import W3ReadySlots

    await worker._ensure_research()
    os.environ["DOXAGENT_W3_RESEARCH_MCP_URL"] = (
        worker.manager._runtime.runtime._settings.w3_research_mcp_url
    )
    worker.physical_slots = W3ReadySlots(
        worker.manager,
        worker.manager._workspaces,
        SimpleNamespace(w3_ready_sol=6, w3_ready_luna=6),
        worker.server.config.app,
    )

    async def configure(configuration):
        key = await worker.physical_slots.configure(configuration)
        return dict(scope=key, ready=False)

    async def claim(request):
        return await worker.physical_slots.claim(request, wait=True)

    worker.configure_w3_ready = configure
    worker.claim_w3_ready = claim

    async def maintain():
        # Mirror the existing app.prepare_assets cadence in this disposable
        # embedded fixture; no new production task or timer is introduced.
        while True:
            for key in list(worker.physical_slots.configs):
                worker.physical_slots._schedule_fill(key)
            await asyncio.sleep(30)

    worker.ready_maintenance = asyncio.create_task(maintain())


async def physical_stock(worker, expected, *, timeout=180):
    from contextlib import closing

    until = time.monotonic() + timeout
    while time.monotonic() < until:
        for key in list(worker.physical_slots.configs):
            worker.physical_slots._schedule_fill(key)
        with closing(worker.manager.store.connect()) as db:
            rows = db.execute(
                "SELECT coalesce(json_extract(config,'$.profile.inventory_group'),'ordinary'),count(*) FROM w3_ready_slots WHERE state='READY' GROUP BY 1"
            ).fetchall()
        if dict(rows) == expected:
            return dict(rows)
        await asyncio.sleep(0.1)
    raise TimeoutError("physical READY stock did not settle: " + str(rows))


def run(options):
    from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
    from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope, W3ContextVersionPin
    from doxagent.persistent_runtime_v2.w3 import (
        CodexW3AgentRunner,
        W3ExecutionEnvironment,
        W3PreparedContext,
    )
    from doxagent.persistent_runtime_v2.w3_execution import W3Execution
    from doxagent.w3_backtest.runner import FrozenContextProvider
    from tests.test_lightweight_runtime import light_runtime

    root = options.root
    root.mkdir(parents=True, exist_ok=True)
    forwarder = BudgetForwarder(options.budget_root or root, options.limit)
    worker, workspace = factory(root / "worker", forwarder, physical=options.physical)
    runtime, journal, clock = light_runtime(root / "runtime")
    native = json.loads(options.message.read_text(encoding="utf-8-sig"))
    original = native["case"]
    clock[0] = datetime.fromisoformat(original["created_at"])
    journal.clock = lambda: datetime.now(UTC)
    context = W3PreparedContext(
        version_pin=W3ContextVersionPin(
            running_mode="LIGHTWEIGHT",
            document1_run_id="d1",
            event_library_version=runtime.input_snapshot_loader("IVA").index.version,
        ),
        document1=native["research"]["document1"]["content"],
        document2_publication_state="NOT_APPLICABLE",
        context_cutoffs={"D1": None},
    )
    prompt_root = Path("prompts/persistent_runtime_v2/w3")
    assets = {
        "w3/" + name: (prompt_root / name).read_text(encoding="utf-8")
        for name in ("trade.md", "operations.md")
    }
    if options.offline:
        assets["w3/trade.md"] += "\n\n" + Path("prompts/w3_backtest/backtest.md").read_text(
            encoding="utf-8"
        )
    runtime.execution_bundles.publish(
        runtime.prompts,
        assets=assets,
        orchestration_revision=3,
        w3_contract_version=native["contracts"]["w3_contract_version"],
    )
    runtime._w3_agent = CodexW3AgentRunner(
        worker=worker,
        workspace=workspace,
        context_provider=FrozenContextProvider(context),
        prompt_root=prompt_root,
        journal=journal,
        environment=W3ExecutionEnvironment.offline()
        if options.offline
        else W3ExecutionEnvironment(),
        time_awareness_enabled=True,
        timeout_seconds=300,
        workspace_namespace="fast-isolated-acceptance",
    )
    runtime._w3_agent._wait_v4(worker._ensure_research())
    if options.offline:
        materialized = runtime._w3_agent._run_phase_materialized

        async def historical(**kwargs):
            kwargs["case"].frozen_inputs.setdefault(
                "w3_replay", dict(cutoff_at=original["source"]["message_bus_event_time"])
            )
            return await materialized(**kwargs)

        runtime._w3_agent._run_phase_materialized = historical
    if options.physical:
        runtime._w3_agent._wait_v4(install_physical_ready(worker))
    runtime.fast_lane_config = FastLaneConfig(
        True, frozenset({"IVA"}), frozenset({original["source"]["source_id"]})
    )
    try:
        execution = W3Execution(runtime)
        for label in ("A", "B"):
            execution.prepare_public("IVA", fast_branch=label)
        if options.physical:
            execution.prepare_public("IVA")
            ready = runtime._w3_agent._wait_v4(
                physical_stock(worker, {"ordinary": 6, "fast_sol": 1, "fast_deepseek": 1})
            )
            print(json.dumps(dict(physical_ready=ready)), flush=True)
            (root / "ready-before.json").write_text(json.dumps(ready))
        source = SourceMessageEnvelope.model_validate(original["source"])
        source = source.model_copy(
            update={"source_message_id": source.source_message_id + "-isolated-" + options.tag}
        )
        case = runtime.execute_message(source)
        if options.offline:
            case.frozen_inputs["w3_replay"] = dict(
                cutoff_at=original["source"]["message_bus_event_time"]
            )
            runtime.repository.save_case(case)
        if options.web_probe:
            from doxagent.codex_worker.schema import WorkerRunRequest
            from doxagent.persistent_runtime_v2.fast_lane import branch_case
            from doxagent.persistent_runtime_v2.journal import digest

            branch = branch_case(case, "B")
            _, new_entry, compatibility, layout = execution._thread_signature(branch)
            template = execution.registry.find_ready_template(
                digest([None if new_entry else "IVA", compatibility, layout]), compatibility
            )
            profile = runtime._w3_agent._ready_configuration(branch, template)["profile"]

            async def probe():
                prepared = await worker.claim_w3_ready(
                    dict(
                        case_id=case.case_id + "-web",
                        record_id=case.case_id + "-web",
                        parent_thread_id=template["thread_id"],
                        profile=profile,
                    )
                )
                request = WorkerRunRequest(
                    workflow_version="persistent_runtime_w3_v1",
                    research_lane="persistent_runtime",
                    run_id=prepared["run_id"],
                    ticker="IVA",
                    node="persistent_runtime_w3",
                    agent_role="w3_duty_trading_expert",
                    attempt_id="web-probe",
                    thread_id=prepared["thread_id"],
                    task_phase="trade_decision",
                    model="deepseek/deepseek-v4.1-flash-1017",
                    model_provider="dox_openrouter_fast",
                    effort="high",
                    read_only=True,
                    data_mcp_enabled=False,
                    research_assets_mcp_enabled=False,
                    web_search_mode="live",
                    w3_harness_profile="w3-lean-v2",
                    w3_entry_version="w3-entry-v6",
                    timeout_seconds=180,
                    allow_subagents=False,
                    max_subagents=0,
                    prompt="This is an isolated Web capability probe, not a trading case. Execute Web Search now for the latest FDA Inventiva lanifibranor NATiV3 announcement. Use the search result and give its actual URL and publication date in reason. Return the inherited four fields with decision NO_TRADE. Do not answer from memory or claim a search you did not execute.",
                    output_schema=case.frozen_inputs["w3_contracts"]["w3_trade_schema"],
                )
                job = await worker.run(request)
                (root / "web-result.json").write_text(job.model_dump_json(indent=2))
                print(
                    json.dumps(
                        dict(
                            web_probe_status=job.status,
                            output=job.final_response,
                            error=job.error_message,
                        )
                    ),
                    flush=True,
                )
                return job

            runtime._w3_agent._wait_v4(probe())
        started = time.monotonic()
        runtime.dispatch_pending_effects()
        deadline = time.monotonic() + 600
        first = None
        while time.monotonic() < deadline:
            outputs = [
                v
                for v in journal.values("fast_lane_shadow_intents")
                if v["case_id"] == case.case_id
            ]
            if outputs and first is None:
                first = (time.monotonic() - started) * 1000
                print(json.dumps(dict(first_intent_ms=first)), flush=True)
            stages = [
                execution.registry.stage(case.case_id, "trade_decision:" + k) for k in ("A", "B")
            ]
            if (
                all(s and (s.get("result_json") or s["status"] == "FAILED") for s in stages)
                and not runtime.realtime_w3_active()
            ):
                break
            time.sleep(0.02)
        else:
            raise TimeoutError("isolated race did not settle")
        if not options.trade_only:
            runtime.process_pending_effects()
        saved = runtime.repository.get_case(case.case_id)
        result = dict(
            case_id=case.case_id,
            first_intent_ms=first,
            total_ms=(time.monotonic() - started) * 1000,
            decision=saved.w3_trade_decision,
            operations_status=saved.w3_operations_status,
            branches=[
                execution.registry.stage(case.case_id, "trade_decision:" + k) for k in ("A", "B")
            ],
            shadow_intents=journal.values("fast_lane_shadow_intents"),
            ordinary_intents=journal.values("trade_intents"),
            paid_requests=forwarder.model_count,
        )
        (root / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
        print(
            json.dumps(
                {
                    k: v
                    for k, v in result.items()
                    if k not in {"branches", "shadow_intents", "ordinary_intents"}
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        assert not result["ordinary_intents"]
        assert all(s.get("result_json") for s in result["branches"]), result["branches"]
    finally:
        runtime.close()
        forwarder.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--message", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=14)
    parser.add_argument("--web-probe", action="store_true")
    parser.add_argument("--tag", default="1")
    parser.add_argument("--budget-root", type=Path)
    parser.add_argument("--physical", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--trade-only", action="store_true")
    arguments = parser.parse_args()
    run(arguments)
