"""NWD uses existing Supabase authentication and CAS; no unauthenticated routes."""

from fastapi.testclient import TestClient

from doxagent.api_v2.app import PREFIX, create_app
from doxagent.nwd.repository import NwdRepository
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.v2_control.repository import ControlRepository
from doxagent.v2_read.repository import ReadStore
from tests.v2_backend.test_api import OfflineAuth


def test_strategy_auth_control_and_cases(tmp_path, monkeypatch):
    store = ReadStore(tmp_path / "read.sqlite3")
    store.migrate()
    journal = RuntimeJournal(tmp_path / "runtime.sqlite3")
    control = ControlRepository(journal)
    control.migrate()
    NwdRepository(journal)
    app = create_app(store=store, control=control, auth=OfflineAuth())
    route = PREFIX + "/strategies/nwd"
    with TestClient(app) as client:
        assert client.get(route).status_code == 401
        assert client.post(route, json={"revision": 0, "enabled": True}).status_code == 401
        headers = {"Authorization": "Bearer offline"}
        value = client.get(route, headers=headers)
        assert value.status_code == 200
        assert not value.json()["data"]["config"]["enabled"]
        assert (
            client.post(route, headers=headers, json={"revision": 0, "enabled": True}).status_code
            == 409
        )
        monkeypatch.setenv("DOXAGENT_NWD_INSTALLED", "true")
        result = client.post(
            route,
            headers=headers,
            json={"revision": 0, "enabled": True, "service_tier": "default", "test_mode": True},
        )
        assert result.status_code == 200, result.text
        assert result.json()["data"]["revision"] == 1
        assert result.json()["data"]["test_mode"] is True
        kept = client.post(route, headers=headers, json={"revision": 1, "enabled": True})
        assert kept.status_code == 200 and kept.json()["data"]["test_mode"] is True
        assert (
            client.post(route, headers=headers, json={"revision": 0, "enabled": False}).status_code
            == 409
        )
        assert client.get(route + "/cases/absent", headers=headers).status_code == 404
        assert client.get(route + "?limit=1000", headers=headers).status_code == 422
        assert journal.get("ticker_control", "NWD") is None
