"""Authenticated, independent strategy control and bounded experiment reads."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from doxagent.nwd.factory import installed
from doxagent.nwd.repository import NwdRepository

from .errors import ApiFailure


class Configure(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)
    enabled: bool
    service_tier: str = "default"
    test_mode: bool | None = None


def install(app):
    def respond(request, data):
        revision = hashlib.sha256(
            json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        return JSONResponse(
            {
                "data": data,
                "meta": {
                    "contract_version": "2.0.0-draft.2",
                    "workflow_generation": "V2",
                    "request_id": request.state.request_id,
                    "view_id": None,
                    "scope_key": "strategy:NWD",
                    "as_of": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    "representation_revision": revision,
                    "freshness": "FRESH",
                    "refresh_error": None,
                },
            }
        )

    def repo():
        return NwdRepository(app.state.control.journal, initialize=False)

    @app.get("/api/doxagent/v2/strategies/nwd")
    async def status(request: Request, limit: int = 50):
        if not 1 <= limit <= 100:
            raise ApiFailure("VALIDATION_FAILED", 422)

        def read():
            r = repo()
            return {
                "strategy_id": "NWD",
                "mode": "INTENTS_ONLY",
                "installed": installed(),
                "config": r.config().model_dump(),
                "effective": r.journal.get("nwd_control", "applied"),
                "cases": r.list_cases(limit),
            }

        return respond(request, await asyncio.to_thread(read))

    @app.post("/api/doxagent/v2/strategies/nwd")
    async def configure(request: Request):
        if request.state.principal.read_only:
            raise ApiFailure("FORBIDDEN", 403)
        try:
            body = Configure.model_validate(await request.json())
            if body.enabled and not installed():
                raise ApiFailure("NWD_NOT_INSTALLED", 409)
            values = body.model_dump(exclude={"revision"}, exclude_none=True)
            value = await asyncio.to_thread(repo().configure, values, body.revision)
            return respond(request, value.model_dump())
        except ValueError as exc:
            raise ApiFailure(
                "NWD_REVISION_CHANGED"
                if str(exc) == "NWD_REVISION_CHANGED"
                else "VALIDATION_FAILED",
                409 if str(exc) == "NWD_REVISION_CHANGED" else 422,
            ) from exc

    @app.get("/api/doxagent/v2/strategies/nwd/cases/{identity}")
    async def detail(identity: str, request: Request):
        value = await asyncio.to_thread(repo().detail, identity)
        if value is None:
            raise ApiFailure("RESOURCE_NOT_FOUND", 404)
        return respond(request, value)
