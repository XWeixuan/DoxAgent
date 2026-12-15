"""Async internal client used by the orchestrator to reach codex-worker."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import time
from contextvars import ContextVar
from typing import Any, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from doxagent.codex_runtime.capabilities import CapabilityTokenCodec
from doxagent.codex_runtime.errors import WorkerUnavailable
from doxagent.codex_worker.schema import (
    WorkerJob,
    WorkerRunRequest,
    WorkspaceFileResponse,
    WorkspaceInventory,
)
from doxagent.observations.models import PersistedObservation
from doxagent.w3_timing import observed, span


def dispatch_job_id(request):
    if not request.idempotency_key:
        raise ValueError("job recovery requires the original idempotency key")
    return hashlib.sha256(f"{request.run_id}:{request.idempotency_key}".encode()).hexdigest()


class CodexWorkerClient(Protocol):
    async def run(self, request: WorkerRunRequest) -> WorkerJob: ...
    async def cancel(self, job_id: str) -> WorkerJob | None: ...


class WorkspaceClient(Protocol):
    async def write_text(
        self, run_id: str, relative_path: str, content: str
    ) -> WorkspaceFileResponse: ...
    async def read_text(self, run_id: str, relative_path: str) -> WorkspaceFileResponse: ...
    async def inventory(self, run_id: str, *, prefixes=None) -> WorkspaceInventory: ...
    async def inventory_query(
        self, run_id: str, *, paths=(), prefixes=()
    ) -> WorkspaceInventory: ...
    async def read_attempt_observations(
        self, run_id: str, attempt_id: str
    ) -> list[PersistedObservation]: ...
    async def import_attempt_observations(
        self, run_id: str, attempt_id: str, observations: list[PersistedObservation]
    ) -> list[PersistedObservation]: ...
    async def publish(
        self, run_id: str, paths: list[str], *, release_only=False
    ) -> WorkspaceInventory: ...


class HttpCodexWorkerClient:
    async def start_w3_market(self, manifest):
        response = await self._client.post("/v1/w3/market/start", json=manifest)
        response.raise_for_status()

    async def configure_w3_ready(self, config):
        response = await self._client.post("/v1/w3/ready-slots/configure", json=config)
        response.raise_for_status()
        return response.json()

    async def claim_w3_ready(self, request):
        from doxagent.codex_runtime.errors import W3PreparationError

        for _ in range(40):
            try:
                response = await self._client.post("/v1/w3/ready-slots/claim", json=request)
            except httpx.TransportError as exc:
                raise W3PreparationError(
                    "w3_prepare_pending", "Claim response unavailable; query the original binding"
                ) from exc
            if response.status_code == 409:
                try:
                    detail = response.json().get("detail", {})
                except ValueError:
                    detail = {}
                if isinstance(detail, dict) and detail.get("code"):
                    raise W3PreparationError(
                        "w3_prepare_pending" if detail.get("retryable") else detail["code"],
                        detail.get("message", detail["code"]),
                    )
            if response.status_code == 409 and "not configured" in response.text:
                raise W3PreparationError(
                    "w3_ready_unconfigured",
                    "Worker needs the existing public Template configuration",
                )
            response.raise_for_status()
            result = response.json()
            if result["status"] == "COMPLETED":
                return result
            if result.get("error"):
                raise W3PreparationError("w3_ready_failed", result["error"])
            await asyncio.sleep(0.1)
        raise W3PreparationError(
            "w3_prepare_pending", "Ready slot is preparing; retry the same binding"
        )

    async def prepare_w3_research(self, ticker, components):
        from doxagent.control_io import read_io

        body = await read_io(json.dumps, {"ticker": ticker, "components": components})
        response = await self._client.post(
            "/v1/w3/research/prepare", content=body.encode('utf-8'),
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        return response.json()["components"]

    async def bind_w3_context(self, case_id, phase, manifest):
        from doxagent.control_io import read_io

        body = await read_io(json.dumps, {"case_id": case_id, "phase": phase, "manifest": manifest})
        response = await self._client.post(
            "/v1/w3/contexts", content=body.encode('utf-8'),
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        return response.json()

    async def stop_w3_market(self, case_id):
        response = await self._client.post("/v1/w3/market/stop", json={"case_id": case_id})
        response.raise_for_status()

    async def release_unused_case(self, case_id, record_id):
        response = await self._client.post(
            "/v1/w3/ready-slots/release-unused", json=dict(case_id=case_id, record_id=record_id)
        )
        response.raise_for_status()
        return response.json()

    async def get_thread_operation(self, key):
        from urllib.parse import quote

        response = await self._client.get("/v1/w3/operations/" + quote(key, safe=""))
        response.raise_for_status()
        return response.json()

    async def ensure_research_pack(self, pack_id: str, files: dict[str, str]) -> None:
        import asyncio

        if not hasattr(self, "_installed_packs"):
            self._installed_packs, self._pack_locks = set(), {}
        async with self._pack_locks.setdefault(pack_id, asyncio.Lock()):
            if pack_id in self._installed_packs:
                return
            response = await self._client.post(f"/v1/research-packs/{pack_id}", json={})
            if response.status_code == 404:
                response = await self._client.post(
                    f"/v1/research-packs/{pack_id}", json={"files": files}
                )
            response.raise_for_status()
            self._installed_packs.add(pack_id)

    async def materialize_case(self, run_id: str, packs: dict, files: dict) -> None:
        response = await self._request(
            "POST",
            f"/v1/workspaces/{run_id}/materialize",
            run_id=run_id,
            operation="write",
            json={"packs": packs, "files": files},
        )
        if response.status_code == 409 and response.json().get("detail") == "research_pack_missing":
            from doxagent.codex_runtime.errors import W3PreparationError

            self._installed_packs.difference_update(packs.values())
            raise W3PreparationError(
                "w3_prepare_pending", "Worker needs the pinned Pack reinstalled"
            )
        response.raise_for_status()

    async def prepare_thread(self, request) -> dict:
        from doxagent.codex_runtime.errors import W3PreparationError

        try:
            return await self._prepare_thread(request)
        except httpx.TransportError as exc:
            raise W3PreparationError(
                "w3_prepare_pending", "Worker prepare status temporarily unavailable"
            ) from exc

    async def _prepare_thread(self, request) -> dict:
        import asyncio
        from urllib.parse import quote

        from doxagent.codex_runtime.errors import W3PreparationError

        url = "/v1/w3/operations/" + quote(request.operation_key, safe="")
        # Always query first after re-entry, including a prior POST timeout.
        response = await self._client.get(url)
        if response.status_code != 404:
            response.raise_for_status()
        try:
            response = await self._client.post(
                "/v1/w3/prepare", json=request.model_dump(mode="json")
            )
        except httpx.TransportError:
            response = await self._client.get(url)
        response.raise_for_status()
        for _ in range(120):
            value = response.json()
            if value["status"] == "COMPLETED":
                return value
            if value["status"] == "FAILED":
                raise W3PreparationError(
                    value.get("error_code") or "w3_prepare_failed",
                    value.get("error_message") or "W3 prepare failed",
                )
            if value.get("step") == "RECONCILING":
                response = await self._client.post(
                    "/v1/w3/prepare", json=request.model_dump(mode="json")
                )
                response.raise_for_status()
            await asyncio.sleep(0.25)
            response = await self._client.get(url)
            response.raise_for_status()
        raise W3PreparationError("w3_prepare_pending", "W3 durable preparation is in progress")

    async def register_template(self, job_id: str) -> dict:
        response = await self._client.post("/v1/threads/register-template", json={"job_id": job_id})
        response.raise_for_status()
        return response.json()

    async def register_legacy_thread(self, job_id: str) -> dict:
        response = await self._client.post("/v1/threads/register-legacy", json={"job_id": job_id})
        response.raise_for_status()
        return response.json()

    @observed("thread.fork_http")
    async def fork_thread(self, request) -> dict:
        response = await self._client.post("/v1/threads/fork", json=request.model_dump(mode="json"))
        response.raise_for_status()
        return response.json()

    async def thread_status(self, thread_id: str) -> dict:
        response = await self._client.get(f"/v1/threads/{thread_id}/status")
        response.raise_for_status()
        return response.json()

    async def delete_thread(self, thread_id: str) -> dict:
        response = await self._client.delete(f"/v1/threads/{thread_id}")
        response.raise_for_status()
        return response.json()

    async def acknowledge_job(self, job_id: str, *, release_resident=False) -> None:
        response = await self._client.post(f"/v1/jobs/{job_id}/acknowledge", params={"release_resident": "true"} if release_resident else None)
        response.raise_for_status()

    def __init__(
        self,
        base_url: str,
        bearer_token: str,
        *,
        capability_secret: str | None = None,
        poll_seconds: float = 0.5,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"Authorization": f"Bearer {bearer_token}"},
            timeout=httpx.Timeout(30, read=60),
            # SSE owns a socket for the model wait. It must not consume a fixed
            # 100-connection budget needed by live W3 materialization/results.
            limits=httpx.Limits(max_connections=None, max_keepalive_connections=20),
            # Local worker traffic must never be diverted through an inherited
            # HTTP(S)_PROXY. Remote worker URLs retain the normal proxy policy.
            trust_env=not _is_loopback_url(base_url),
        )
        self._capabilities = CapabilityTokenCodec(capability_secret) if capability_secret else None
        self._poll_seconds = poll_seconds
        self._workspace_options = ContextVar("workspace_request_options", default=(None, None))
        self._installed_packs = set()
        self._pack_locks = {}

    def workspace_view(self, *, transport_attempts=1):
        return WorkspaceHttpView(self, transport_attempts)

    async def lookup_job(self, request: WorkerRunRequest) -> WorkerJob | None:
        """Only an authenticated, definitive 404 means this dispatch is absent."""
        identity = dispatch_job_id(request)
        job = await self.lookup_job_id(identity)
        if job is None:
            return None
        payload = request.model_dump(mode="json")
        for name in ("task_phase", "web_search_mode"):
            if payload.get(name) is None:
                payload.pop(name, None)
        expected = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        if (job.job_id != identity or job.run_id != request.run_id
            or job.attempt_id != request.attempt_id or job.request_sha256 != expected):
            raise ValueError("persisted Job does not match the frozen dispatch")
        return job

    async def lookup_job_id(self, identity):
        response = await self._client.get(f"/v1/jobs/{identity}")
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return WorkerJob.model_validate(response.json())

    async def run_with_observer(self, request, observer):
        return await self.run(request, on_update=observer)

    async def resume_job(self, request, job, *, on_update=None):
        return await self.run(request, on_update=on_update, existing_job=job)

    async def run(self, request: WorkerRunRequest, *, on_update=None,
                  existing_job: WorkerJob | None = None) -> WorkerJob:
        job = existing_job
        original_request = request
        request = request.model_copy(
            update={"idempotency_key": request.idempotency_key or uuid4().hex}
        )
        unavailable_since: float | None = None
        observed_status = None
        cursor = -1
        post_started = False
        fast = request.deadline_at and str(request.node) == "persistent_runtime_w3"

        async def observe(current):
            nonlocal observed_status
            status = (current.job_id, current.status, current.execution_phase)
            if on_update is not None and status != observed_status:
                import inspect

                from doxagent.control_io import read_io

                update = await read_io(on_update, current)
                if inspect.isawaitable(update):
                    await update
                observed_status = status

        try:
            while job is None or job.status in {"queued", "running"}:
                try:
                    if job is None and str(request.node) == "persistent_runtime_w3":
                        # Reconcile again after ANY unknown POST outcome. Never
                        # reinterpret timeout/5xx as permission to dispatch.
                        job = await self.lookup_job(request)
                        if job is not None and job.status not in {"queued", "running"}:
                            break
                    if job is None:
                        post_started = True
                        if str(request.node) == 'persistent_runtime_w3':
                            from doxagent.w3_timing import mark
                            mark('worker.http_request_started', method='POST')
                        response = await self._client.post('/v1/jobs',json=request.model_dump(mode='json'))
                    else:
                        if str(request.node) == 'persistent_runtime_w3':
                            from doxagent.w3_timing import mark
                            mark('worker.http_request_started', method='GET', job_id=job.job_id)
                        path = f"/v1/jobs/{job.job_id}"
                        if str(request.node) == "event_library_o2_maintain":
                            response = await self._client.get(
                                path, params={"observed": f"{job.status}/{job.execution_phase}"}
                            )
                        else:
                            response = await self._client.get(path)
                    if response.status_code == 429 and not fast:
                        # Admission wait is not a failed execution, even for a full queue.
                        await asyncio.sleep(5)
                        continue
                    response.raise_for_status()
                    if str(request.node) == 'persistent_runtime_w3':
                        from doxagent.w3_timing import mark
                        mark('worker.http_response_received', job_id=job.job_id if job else None)
                    job = WorkerJob.model_validate(response.json())
                    if str(request.node) == 'persistent_runtime_w3' and job.status not in {'queued', 'running'}:
                        mark('worker.terminal_parsed', job_id=job.job_id)
                    await observe(job)
                    unavailable_since = None
                    if job.status in {"queued", "running"}:
                        if str(request.node) == "persistent_runtime_w3":
                            cursor = await self._wait_job_event(
                                job.job_id, cursor, on_update=observe
                            )
                        else:
                            await asyncio.sleep(self._poll_seconds)
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if fast or isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500:
                        raise
                    unavailable_since = unavailable_since or time.monotonic()
                    if time.monotonic() - unavailable_since >= 1800:
                        from .errors import InfrastructureRecoveryExhausted

                        raise InfrastructureRecoveryExhausted(
                            "worker unavailable for 30 minutes; reconcile the same durable job "
                            "before manual recovery"
                        ) from exc
                    # Same request identity / job, never dispatch a second execution.
                    await asyncio.sleep(5)
            from doxagent.ticker_initialization.substeps import capture_worker

            capture_worker(original_request, job)
            if job.error_code == "WORKER_INFRA_RECOVERY_EXHAUSTED":
                from .errors import InfrastructureRecoveryExhausted

                raise InfrastructureRecoveryExhausted(
                    job.error_message or "infrastructure recovery exhausted"
                )
            return job
        except asyncio.CancelledError as exc:
            exc.job_not_submitted = job is None and not post_started
            if job is not None and (fast or original_request.idempotency_key is None):
                await asyncio.shield(self.cancel(job.job_id))
            raise
        except httpx.HTTPError as exc:
            raise WorkerUnavailable(str(exc) or type(exc).__name__) from exc

    async def _wait_job_event(self, job_id, after, *, on_update=None):
        # Durable SSE cursor; reconnect to the same Job. A terminal status with
        # already-ACKed events closes the stream and is fetched once by run().
        async with self._client.stream(
            "GET", f"/v1/jobs/{job_id}/events", params={"after": after}
        ) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:].strip())
                after = max(after, event["sequence"])
                if event["event_type"] in {"job.succeeded", "job.failed", "job.cancelled"}:
                    from doxagent.w3_timing import mark
                    mark('worker.sse_terminal_received', job_id=job_id)
                    return after
                if event["event_type"] == "job.running" and on_update is not None:
                    await on_update(WorkerJob.model_validate(event["payload"]))
        from doxagent.w3_timing import mark
        mark('worker.sse_closed', job_id=job_id)
        return after

    async def cancel(self, job_id: str) -> WorkerJob | None:
        try:
            response = await self._client.delete(f"/v1/jobs/{job_id}")
            if response.status_code == 404:
                return None
            response.raise_for_status()
            return WorkerJob.model_validate(response.json())
        except httpx.HTTPError as exc:
            raise WorkerUnavailable(str(exc) or type(exc).__name__) from exc

    async def write_text(
        self,
        run_id: str,
        relative_path: str,
        content: str,
    ) -> WorkspaceFileResponse:
        with span("workspace.write_http", files=1, bytes=len(content.encode())):
            response = await self._request(
                "PUT",
                f"/v1/workspaces/{run_id}/files/{relative_path}",
                run_id=run_id,
                operation="write",
                json={"content": content},
            )
        return WorkspaceFileResponse.model_validate(response.json())

    async def read_text(self, run_id: str, relative_path: str) -> WorkspaceFileResponse:
        response = await self._request(
            "GET",
            f"/v1/workspaces/{run_id}/files/{relative_path}",
            run_id=run_id,
            operation="read",
            missing_path=relative_path,
        )
        return WorkspaceFileResponse.model_validate(response.json())

    async def inventory(self, run_id: str, *, prefixes=None) -> WorkspaceInventory:
        response = await self._request(
            "GET",
            f"/v1/workspaces/{run_id}",
            run_id=run_id,
            operation="inventory",
            params=[("prefixes", p) for p in prefixes] if prefixes is not None else None,
        )
        return WorkspaceInventory.model_validate(response.json())

    async def inventory_query(self, run_id: str, *, paths=(), prefixes=()) -> WorkspaceInventory:
        paths, prefixes = sorted(set(paths)), sorted(set(prefixes))
        files = {}
        chunks = [(paths[i : i + 512], []) for i in range(0, len(paths), 512)]
        chunks += [([], prefixes[i : i + 32]) for i in range(0, len(prefixes), 32)]
        for selected, directories in chunks:
            response = await self._request(
                "POST",
                f"/v1/workspaces/{run_id}/inventory-query",
                run_id=run_id,
                operation="inventory",
                json={"paths": selected, "prefixes": directories},
            )
            for item in WorkspaceInventory.model_validate(response.json()).files:
                files[item.relative_path] = item
        return WorkspaceInventory(run_id=run_id, files=[files[p] for p in sorted(files)])

    async def snapshot(self, run_id: str, snapshot_id: str, *, initialization_id: str | None = None) -> None:
        await self._request(
            "POST",
            f"/v1/workspaces/{run_id}/snapshots/{snapshot_id}",
            run_id=run_id,
            operation="snapshot",
            params={"initialization_id": initialization_id} if initialization_id else None,
        )

    async def fork_snapshot(self, run_id: str, snapshot_id: str, destination_run_id: str) -> None:
        if self._capabilities is None:
            raise WorkerUnavailable("workspace capability secret is not configured")
        await self._request(
            "POST",
            f"/v1/workspaces/{run_id}/snapshots/{snapshot_id}/fork/{destination_run_id}",
            run_id=run_id,
            operation="snapshot",
            headers={
                "X-Destination-Capability": self._capabilities.issue(
                    run_id=destination_run_id, operations={"write"}
                ),
            },
        )

    async def read_attempt_observations(
        self,
        run_id: str,
        attempt_id: str,
    ) -> list[PersistedObservation]:
        response = await self._request(
            "GET",
            f"/v1/workspaces/{run_id}/attempts/{attempt_id}/observations",
            run_id=run_id,
            operation="read_observations",
        )
        return [PersistedObservation.model_validate(item) for item in response.json()]

    async def import_attempt_observations(
        self,
        run_id: str,
        attempt_id: str,
        observations: list[PersistedObservation],
    ) -> list[PersistedObservation]:
        response = await self._request(
            "POST",
            f"/v1/workspaces/{run_id}/attempts/{attempt_id}/observations",
            run_id=run_id,
            operation="write_observations",
            json=[item.model_dump(mode="json") for item in observations],
        )
        return [PersistedObservation.model_validate(item) for item in response.json()]

    async def publish(
        self, run_id: str, paths: list[str], *, release_only=False
    ) -> WorkspaceInventory:
        response = await self._request(
            "POST",
            f"/v1/workspaces/{run_id}/publish",
            run_id=run_id,
            operation="publish",
            json=paths,
            params={"release_only": "true"} if release_only else None,
        )
        return WorkspaceInventory.model_validate(response.json())

    async def export_workspace(
        self,
        run_id: str,
        *,
        control_attempt_id: str | None = None,
    ) -> bytes:
        params = (
            {"control_attempt_id": control_attempt_id} if control_attempt_id is not None else None
        )
        response = await self._request(
            "GET",
            f"/v1/workspaces/{run_id}/export",
            run_id=run_id,
            operation="export",
            params=params,
        )
        return response.content

    async def _request(
        self,
        method: str,
        path: str,
        *,
        run_id: str,
        operation: str,
        missing_path: str | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        if self._capabilities is None:
            raise WorkerUnavailable("workspace capability secret is not configured")
        # Workspace reads can safely retry a dropped pooled connection. Mutations
        # must surface ambiguous transport failures instead of being replayed.
        override_attempts, timeout_limit = self._workspace_options.get()
        attempts = override_attempts or (3 if method.upper() == "GET" else 1)
        if timeout_limit is not None:
            # Cap every HTTP phase by the remaining recovery window.
            kwargs["timeout"] = httpx.Timeout(min(30, timeout_limit), read=min(60, timeout_limit))
        extra_headers = kwargs.pop("headers", {})
        for attempt in range(attempts):
            token = self._capabilities.issue(run_id=run_id, operations={operation})
            try:
                response = await self._client.request(
                    method,
                    path,
                    headers={**extra_headers, "X-Workspace-Capability": token},
                    **kwargs,
                )
                if response.status_code == 404 and missing_path is not None:
                    raise FileNotFoundError(missing_path)
                response.raise_for_status()
                return response
            except httpx.TransportError as exc:
                if attempt + 1 == attempts:
                    raise WorkerUnavailable(str(exc) or type(exc).__name__) from exc
                await asyncio.sleep(0.25 * (attempt + 1))
            except httpx.HTTPError as exc:
                raise WorkerUnavailable(str(exc) or type(exc).__name__) from exc
        raise AssertionError("workspace request exhausted without a result")

    async def aclose(self) -> None:
        await self._client.aclose()


class WorkspaceHttpView:
    """Workspace-only view; shares transport, never owns or closes the client."""

    def __init__(self, client, attempts):
        self.client, self.attempts = client, attempts

    async def _call(self, method, *args, timeout_limit=None, **kwargs):
        token = self.client._workspace_options.set((self.attempts, timeout_limit))
        try:
            return await method(*args, **kwargs)
        finally:
            self.client._workspace_options.reset(token)

    async def ensure_research_pack(self, *args, **kwargs):
        return await self._call(self.client.ensure_research_pack, *args, **kwargs)

    async def materialize_case(self, *args, **kwargs):
        return await self._call(self.client.materialize_case, *args, **kwargs)

    async def read_text(self, *args, **kwargs):
        return await self._call(self.client.read_text, *args, **kwargs)

    async def write_text(self, *args, **kwargs):
        return await self._call(self.client.write_text, *args, **kwargs)

    async def inventory(self, *args, **kwargs):
        return await self._call(self.client.inventory, *args, **kwargs)

    async def inventory_query(self, *args, **kwargs):
        return await self._call(self.client.inventory_query, *args, **kwargs)

    async def publish(self, *args, **kwargs):
        return await self._call(self.client.publish, *args, **kwargs)

    async def snapshot(self, *args, **kwargs):
        return await self._call(self.client.snapshot, *args, **kwargs)

    async def fork_snapshot(self, *args, **kwargs):
        return await self._call(self.client.fork_snapshot, *args, **kwargs)


def _is_loopback_url(value: str) -> bool:
    host = urlsplit(value).hostname
    if host is None:
        return False
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
