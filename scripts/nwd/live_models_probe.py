"""Isolated real Root -> registered Fork -> Trade PoC, with no business output sink."""

import asyncio
import json
import os
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from openai_codex import CodexConfig

from doxagent.codex_worker.capsules import CapsuleRuntime
from doxagent.codex_worker.jobs import WorkerJobManager
from doxagent.codex_worker.local_client import EmbeddedCodexWorkerClient
from doxagent.codex_worker.workspace_store import LocalWorkspaceStore
from doxagent.nwd.models import Models
from doxagent.persistent_runtime_v2.journal import RuntimeJournal


async def main():
    home = Path("/tmp/nwd-home")
    home.mkdir()
    shutil.copyfile("/run/nwd-auth.json", home / "auth.json")
    os.environ["CODEX_HOME"] = str(home)
    config = CodexConfig(
        codex_bin="/opt/doxagent/codex-runtime/codex",
        env={"CODEX_HOME": str(home)},
        config_overrides=("features.plugins=false", "features.memories=false"),
    )
    os.environ["DOXAGENT_CODEX_RUNTIME_BIN"] = "/opt/doxagent/codex-runtime/codex"
    os.environ["DOXAGENT_CODEX_CAPABILITY_SECRET"] = "isolated-nwd-probe"
    os.environ["DOXAGENT_CODEX_CONTAINER_ISOLATION"] = "true"
    runtime = CapsuleRuntime(Path("/tmp/nwd-work"))
    manager = WorkerJobManager(
        runtime, LocalWorkspaceStore("/tmp/nwd-work"), launch_interval_seconds=0.05
    )
    manager.thread_lifecycle.transport.config = config
    client = EmbeddedCodexWorkerClient(manager)
    models = Models(
        client,
        None,
        RuntimeJournal("/tmp/nwd-runtime.sqlite3"),
        "/opt/nwd/prompts/persistent_runtime_v2",
    )
    now = datetime.now(UTC)
    case = dict(
        case_id="nwd:isolated-full-chain",
        created_at=now.isoformat(),
        target_ticker="MU",
        service_tier="default",
        publication=dict(
            lower=now.isoformat(),
            upper=(now + timedelta(seconds=1)).isoformat(),
            precision="second",
            evidence="synthetic-probe",
        ),
        message=dict(
            title="Synthetic capability test: ordinary marketing notice",
            body=(
                "This is an isolated synthetic test. Micron announces a routine reminder "
                "of an unchanged conference schedule. No new commercial facts."
            ),
            published_at=now.isoformat(),
            url="https://example.invalid/nwd-probe",
        ),
        horizon="Synthetic test only. Never submit orders or maintain operations.",
    )

    async def dispatch():
        return True

    started = time.monotonic()
    try:
        value, receipt = await models.w3(case, dispatch)
        # Same durable request after a caller restart must return the same completed job.
        again, repeated = await models.w3(case, dispatch)
        expired = {
            **case,
            "case_id": "nwd:expired-before-send",
            "publication": {
                **case["publication"],
                "lower": (datetime.now(UTC) - timedelta(seconds=100)).isoformat(),
            },
        }
        expiry_guard = False
        try:
            await models.w3(expired, dispatch)
        except RuntimeError as exc:
            expiry_guard = "NWD_INPUT_EXPIRED_BEFORE_SEND" in str(exc)
        assert expiry_guard, "expired input reached a model turn"
        peak = Path("/sys/fs/cgroup/memory.peak")
        model_receipt = Path(
            "/tmp/nwd-work/nwd-isolated-full-chain/attempts/trade/audit/model_selection.json"
        )
        print(
            json.dumps(
                dict(
                    status="completed",
                    result=value,
                    receipt=receipt,
                    same_job=receipt["job_id"] == repeated["job_id"],
                    same_result=value == again,
                    actual_send_expiry_guard=expiry_guard,
                    peak_memory_bytes=int(peak.read_text()) if peak.exists() else None,
                    model_selection=json.loads(model_receipt.read_text()),
                    seconds=round(time.monotonic() - started, 3),
                    tier="default",
                    ordinary_case=False,
                    research_mcp=False,
                ),
                ensure_ascii=True,
            )
        )
    except Exception as exc:
        with manager.store.connect() as db:
            jobs = [json.loads(r[0]) for r in db.execute("SELECT payload FROM jobs")]
        print(
            json.dumps(
                dict(
                    error=str(exc),
                    jobs=[
                        {
                            k: v
                            for k, v in j.items()
                            if k
                            in {
                                "status",
                                "job_id",
                                "thread_id",
                                "error_code",
                                "error_message",
                                "execution_phase",
                                "telemetry",
                            }
                        }
                        for j in jobs
                    ],
                ),
                ensure_ascii=True,
            )
        )
        raise
    finally:
        await manager.close()


if __name__ == "__main__":
    asyncio.run(main())
