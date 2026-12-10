"""Commit SDK completion before notifying the controller across the process pipe."""

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from .schema import WorkerRunRequest


def receipt_path(root: Path, request: WorkerRunRequest) -> Path:
    identity = request.run_id + ":" + (request.idempotency_key or request.attempt_id)
    return root / "worker-results" / (hashlib.sha256(identity.encode()).hexdigest() + ".json")


def completed_result(root, request):
    try:
        data = json.loads(receipt_path(root, request).read_text(encoding='utf-8'))
        timing = data.get('execution_timing') or {}
        completed, deadline = timing.get('sdk_completed_monotonic'), timing.get('sdk_deadline_monotonic')
        if (data.get('status') in {'completed', 'succeeded', 'success'}
                and completed is not None and deadline is not None and completed <= deadline):
            return data
    except (OSError, ValueError):
        pass
    return None


def needs_final_commit(node, completed, final):
    # O2 already paid for and durably recorded these business fields. Enriched
    # accounting travels in the original terminal Job, without another fsync.
    fields = ('thread_id', 'turn_id', 'status', 'final_response', 'error_message')
    return (str(node) != 'event_library_o2_maintain' or completed is None
            or any(completed.get(k) != final.get(k) for k in fields))


def commit(path: Path, result: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        json.dump(result, file, ensure_ascii=False)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)
    if os.name == "posix":
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
