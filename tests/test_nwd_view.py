"""Display reads count the full NWD scope, preserve Native boundaries and never write."""

import json
from contextlib import contextmanager
from pathlib import Path

from jsonschema import Draft7Validator

from doxagent.api_v2.nwd_view import NwdView
from doxagent.nwd.freshness import publication
from doxagent.nwd.repository import NwdRepository
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from tests.test_nwd import message


def fixture(tmp_path):
    journal = RuntimeJournal(tmp_path / "runtime.sqlite3")
    repo = NwdRepository(journal)
    repo.configure({"enabled": True, "test_mode": True}, 0)
    ids = []
    for i in range(62):
        m = message().model_copy(update={"body": "long article " * 4000})
        ids.append(
            repo.accept(
                m,
                "businesswire_massive",
                [{"ticker": "MU", "name": "Micron", "internal": "hidden"}],
                publication(m, "businesswire_massive").model_dump(mode="json"),
                str(i),
                1,
            )
        )
    repo.transition(
        ids[0],
        "W3_PENDING",
        w4n_result={"decision": "PASS", "reason": "long reason " * 3000, "target_ticker": "MU"},
    )
    repo.transition(
        ids[0],
        "INTENT_RECORDED",
        target_ticker="MU",
        w3_result={
            "decision": "LONG",
            "reason": "trade reason " * 3000,
            "prior_expectation": None,
            "expectation_delta": None,
        },
        w3_receipt={"telemetry": "internal receipt " * 3000},
    )
    repo.transition(
        ids[1],
        "DROPPED",
        w4n_result={"decision": "DROP", "reason": "routine", "target_ticker": None},
    )
    repo.transition(ids[2], "EXPIRED")
    repo.transition(ids[3], "FAILED")
    return journal, ids


def test_dashboard_full_scope_without_message_or_receipt_expansion(tmp_path, monkeypatch):
    journal, ids = fixture(tmp_path)
    reads = []
    original = journal.content.files.read_all
    monkeypatch.setattr(
        journal.content.files,
        "read_all",
        lambda identity: (reads.append(identity), original(identity))[1],
    )
    statements = []
    transaction = journal.transaction

    @contextmanager
    def traced(**kwargs):
        assert kwargs.get("write") is False
        with transaction(**kwargs) as db:
            db.set_trace_callback(statements.append)
            yield db

    monkeypatch.setattr(journal, "transaction", traced)
    result = NwdView(journal).status(50)
    assert result["metrics"] == dict(
        admitted=62, w4n_pass=1, w4n_drop=1, intents=1, active=58, expired=1, failed=1
    )
    assert len(result["cases"]) == 50
    assert len(reads) == 1  # only the long W4N result, never a news body or telemetry file
    assert not any(
        s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "BEGIN IMMEDIATE"))
        for s in statements
    )
    assert all("message" not in c and "w3_receipt" not in c for c in result["cases"])
    assert "$doxagent_content_v1" not in json.dumps(result)
    reads.clear()
    detail = NwdView(journal).case(ids[0])
    assert detail["state"] == "AVAILABLE"
    assert detail["data"]["summary"]["w3_decision"] == "LONG"
    assert len(detail["data"]["message"]["body"]) > 16000
    assert detail["data"]["candidates"] == [{"ticker": "MU", "name": "Micron"}]
    assert "internal receipt" not in json.dumps(detail)
    assert "$doxagent_content_v1" not in json.dumps(detail)
    # Validate actual Native-backed responses against the same generated wire contract as UI.
    schema = json.loads(Path("frontend/v2/src/core/wire-schema.json").read_text(encoding="utf-8"))
    meta = dict(
        contract_version="2.0.0-draft.2",
        workflow_generation="V2",
        request_id="test",
        view_id=None,
        scope_key="strategy:NWD",
        as_of="2026-12-23T00:00:00Z",
        representation_revision="test",
        freshness="FRESH",
        refresh_error=None,
    )
    for name, data in [
        ("WireNwdCase", detail),
        ("WireNwdStatus", dict(strategy_id="NWD", mode="INTENTS_ONLY", installed=True, **result)),
    ]:
        Draft7Validator({**schema, "$ref": "#/definitions/" + name}).validate(
            dict(data=data, meta=meta)
        )


def test_empty_counts_and_missing_case_are_distinct(tmp_path):
    view = NwdView(RuntimeJournal(tmp_path / "runtime.sqlite3"))
    assert set(view.status(50)["metrics"].values()) == {0}
    assert view.case("nwd:missing") is None
