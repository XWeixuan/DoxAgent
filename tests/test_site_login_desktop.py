from __future__ import annotations

import importlib.util
import os
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType

import pytest


def _load_admin() -> ModuleType:
    path = Path(__file__).parents[1] / "deploy" / "site-login-admin.py"
    spec = importlib.util.spec_from_file_location("site_login_admin", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def admin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = _load_admin()
    monkeypatch.setattr(module, "STATE_DIR", tmp_path)
    monkeypatch.setattr(module, "SESSION_FILE", tmp_path / "session.json")
    monkeypatch.setattr(module, "LOCK_FILE", tmp_path / "session.lock")
    monkeypatch.setattr(module, "_locked", nullcontext)
    return module


def _inventory_responses(method: str, path: str, payload=None, *, timeout: int = 45):
    del method, payload, timeout
    if path == "/v1/maintenance/inventory":
        return {
            "status": "READY",
            "profiles": [
                {
                    "row_id": f"barrons-{n}",
                    "profile_id": f"barrons-{n}",
                    "identity_id": f"barrons-{n}",
                    "site_id": "barrons",
                    "site_name": "Barron's",
                    "profile_role": role,
                    "combination_id": f"barrons-{n}",
                    "runtime_kind": "managed_playwright",
                    "site_enabled": True,
                    "egress_enabled": True,
                    "egress_id": egress,
                    "egress_node": "Test node",
                    "auth_state": "VALID" if n == 1 else "UNKNOWN",
                    "session_revision": 2 if n == 1 else 0,
                    "verification_url": "https://www.barrons.com/articles/example",
                }
                for n, role, egress in [
                    (1, "primary", "us-standard-5"),
                    (2, "backup", "jp-standard-6"),
                ]
            ],
        }
    if path == "/v1/sites":
        return [
            {
                "head": {"enabled": True},
                "spec": {
                    "site_id": "barrons",
                    "display_name": None,
                    "auth": {
                        "requirement": "required",
                        "login_url": "https://www.barrons.com/login",
                        "verification_url": "https://www.barrons.com/articles/example",
                    },
                    "access": {
                        "combinations": [
                            {
                                "combination_id": "barrons-1",
                                "profile_id": "barrons-1",
                                "egress_id": "us-standard-5",
                                "priority": 10,
                            },
                            {
                                "combination_id": "barrons-2",
                                "profile_id": "barrons-2",
                                "egress_id": "jp-standard-6",
                                "priority": 20,
                            },
                        ]
                    },
                },
            }
        ]
    if path == "/v1/profiles":
        return [
            {
                "profile_id": "barrons-1",
                "auth_state": "VALID",
                "session_revision": 2,
            },
            {
                "profile_id": "barrons-2",
                "auth_state": "UNKNOWN",
                "session_revision": 0,
            },
        ]
    if path == "/v1/egresses":
        return [
            {
                "egress_id": "us-standard-5",
                "node_ref": "US node",
                "enabled": True,
            },
            {
                "egress_id": "jp-standard-6",
                "node_ref": "JP node",
                "enabled": True,
            },
        ]
    if path == "/v1/combinations/barrons":
        return {"combinations": {}}
    raise AssertionError(path)


def test_inventory_exposes_safe_profile_status_without_secrets(admin, monkeypatch) -> None:
    monkeypatch.setattr(admin, "_request", _inventory_responses)
    monkeypatch.setattr(admin, "_vnc_ready", lambda: True)
    result = admin.command_list()

    assert [row["profile_role"] for row in result["profiles"]] == ["primary", "backup"]
    assert result["profiles"][0]["auth_state"] == "VALID"
    assert result["profiles"][0]["combination_id"] == "barrons-1"
    assert result["profiles"][1]["auth_state"] == "UNKNOWN"
    assert "login_token" not in repr(result)


def test_open_persists_root_session_but_never_returns_token(admin, monkeypatch) -> None:
    def request(method: str, path: str, payload=None, *, timeout: int = 45):
        if path == "/v1/profiles/barrons-1/login:open":
            return {"login_token": "a" * 32, "url": "https://www.barrons.com/login"}
        return _inventory_responses(method, path, payload, timeout=timeout)

    monkeypatch.setattr(admin, "_request", request)
    monkeypatch.setattr(admin, "_vnc_ready", lambda: True)
    result = admin.command_open("barrons-1")

    assert result["ok"] is True
    assert "login_token" not in result
    assert result["browser_host"] == "www.barrons.com"
    assert "browser_url" not in result
    stored = admin._read_session()
    assert stored["login_token"] == "a" * 32
    if os.name == "posix":
        assert admin.SESSION_FILE.stat().st_mode & 0o777 == 0o600
    with pytest.raises(admin.AdminError, match="already under login maintenance"):
        admin.command_open("barrons-2")


def test_open_selects_browser_before_checking_stale_viewer(admin, monkeypatch) -> None:
    opened = False

    def request(method, path, payload=None, *, timeout=45):
        nonlocal opened
        if path == "/v1/profiles/barrons-1/login:open":
            opened = True
            return {"login_token": "a" * 32, "url": "https://www.barrons.com/login"}
        return _inventory_responses(method, path, payload, timeout=timeout)

    monkeypatch.setattr(admin, "_request", request)
    monkeypatch.setattr(admin, "_vnc_ready", lambda: opened)
    assert admin.command_open("barrons-1")["ok"]


def test_verify_uses_registry_url_preserves_session_and_reports_entitlement(
    admin, monkeypatch
) -> None:
    admin._write_session(
        {
            "profile_id": "barrons-1",
            "site_id": "barrons",
            "site_name": "Barron's",
            "login_token": "b" * 32,
            "opened_at": "2026-09-21T00:00:00+00:00",
            "viewer_pid": None,
        }
    )
    calls: list[tuple[str, str, object]] = []

    def request(method: str, path: str, payload=None, *, timeout: int = 45):
        calls.append((method, path, payload))
        if path == "/v1/profiles/barrons-1:verify":
            assert payload == {
                "article_url": "https://www.barrons.com/articles/example",
                "login_token": "b" * 32,
            }
            return {
                "profile": {"auth_state": "ENTITLEMENT_MISSING"},
                "reason": "subscription_required",
            }
        if path == "/v1/profiles/login:close":
            return {"closed": True}
        return _inventory_responses(method, path, payload, timeout=timeout)

    monkeypatch.setattr(admin, "_request", request)
    monkeypatch.setattr(admin, "_vnc_ready", lambda: True)
    result = admin.command_verify("barrons-1", None)

    assert result["auth_state"] == "ENTITLEMENT_MISSING"
    assert "account is valid" not in result["message"]
    assert result["closed"] is False
    assert admin.SESSION_FILE.exists()  # Failed proof must preserve the maintenance scene.
    assert all(path != "/v1/profiles/login:close" for _, path, _ in calls)


def test_region_label_prefers_actual_node_country_over_stable_slot_name():
    path = Path(__file__).parents[1] / "deploy" / "site-login-ui.py"
    spec = importlib.util.spec_from_file_location("site_login_ui", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert (
        module.region_label("us-standard-5", "🇳🇱 荷兰标准 IEPL 专线 2")
        == "Netherlands (us-standard-5)"
    )
    assert (
        module.region_label("jp-standard-6", "🇩🇪 德国标准 IEPL 专线 2") == "Germany (jp-standard-6)"
    )
    assert module.region_label("de-standard-1", "Legacy node") == "Germany (de-standard-1)"


@pytest.mark.parametrize(
    "value",
    [
        "http://www.barrons.com/articles/example",
        "https://user:pass@www.barrons.com/articles/example",
        "not-a-url",
    ],
)
def test_advanced_verification_url_requires_safe_https(admin, value: str) -> None:
    with pytest.raises(admin.AdminError):
        admin._validate_override_url(value)


def test_desktop_files_keep_terminal_and_docker_access_disabled() -> None:
    root = Path(__file__).parents[1]
    desktop = (root / "deploy" / "doxagent-site-login.desktop").read_text(encoding="utf-8")
    installer = (root / "deploy" / "install-site-login-desktop.sh").read_text(encoding="utf-8")
    assert "Terminal=false" in desktop
    assert "usermod -aG docker" not in installer
    assert "NOPASSWD: /usr/local/sbin/doxagent-site-login-admin *" in installer


def test_login_tasks_deduplicate_account_and_exclude_subscription_and_challenge():
    path = Path(__file__).parents[1] / "deploy" / "site-login-ui.py"
    spec = importlib.util.spec_from_file_location("site_login_ui", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    row = dict(row_id='a', site_id='ft', identity_id='ft-1', auth_state='REAUTH_REQUIRED', login_required=True)
    rows = {'a':row, 'b':dict(row,row_id='b'), 'c':dict(row,row_id='c',identity_id='ft-2',auth_state='ENTITLEMENT_MISSING'),
            'd':dict(row,row_id='d',identity_id='ft-3',login_required=False)}
    assert list(module.login_tasks(rows, [])) == ['a']
    assert not module.login_tasks(rows, [{'identity_id':'ft-1','state':'WAITING_HUMAN'}])
    assert not module.login_tasks({'a':dict(row,auth_state='VALID')}, [])
