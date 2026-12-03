from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from doxagent.api_v2.app import PREFIX, create_app
from doxagent.api_v2.dto import available, missing, validate
from doxagent.api_v2.runtime import runtime_metrics_data
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.v2_control.repository import ControlRepository
from doxagent.v2_read.decision_metrics import project, w4_projection
from doxagent.v2_read.repository import ReadStore
from tests.v2_backend.test_api import OfflineAuth
from tests.v2_backend.test_trade_outcomes import case


def summary(identity, day="2026-09-29"):
    return {**case(), "case_id": identity, "semantic_day": day,
            "initial_route": "ARCHIVE", "resolved_route": "ARCHIVE",
            "completed_at": missing(), "duration_seconds": missing(),
            "results": ["ARCHIVE"], "running_mode": "LIGHTWEIGHT",
            "final_novelty": available("OLD"),
            "trade": dict(intent_count=0, state="NOT_APPLICABLE", reason_codes=[])}


def seed(store, identity, status, decision, *, ticker="MU", day="2026-09-29", mode="LIGHTWEIGHT"):
    native = dict(case_id=identity, version_pin=dict(running_mode=mode), runtime_mode="REALTIME",
                  w1_final=dict(result="OLD"), w2_final=None, w4_status=status,
                  w4_result=dict(decision=decision) if decision else None)
    current = summary(identity, day)
    incoming = [dict(kind="native:runtime_v2_cases", ticker=ticker, id=identity, data=native)]
    updated, tag, counts = project(store, ticker, current, incoming)
    validate("CaseSummary", updated)
    record = dict(kind="case", ticker=ticker, id=identity, source_id="news", day=day,
                  sort=identity, data=updated)
    return store.ingest("fixture", identity + str(status) + str(decision),
                        [*incoming, record, tag], contributions=counts)


def view(seq, days=None):
    return dict(seq=seq, as_of="2026-09-29T12:00:00Z", wire=dict(period=dict(selected="CURRENT_TRADING_DAY",
                current=dict(trading_days=days or ["2026-09-29"]), previous=None,
                comparison_applicable=False)))


@pytest.mark.parametrize("status,decision,expected", [
    ("OK", "PASS", "PASS"), ("OK", "DROP", "DROP"),
    ("SKIPPED_SOURCE", "PASS", None), ("FAILED", "PASS", None),
    (None, "PASS", None), ("OK", None, None),
])
def test_only_successful_model_verdicts_contribute(status, decision, expected):
    updated, counts = w4_projection(dict(version_pin=dict(running_mode="LIGHTWEIGHT"),
        w4_status=status, w4_result=dict(decision=decision)), summary("one"), "MU")
    assert updated["w4_decision"] == expected
    assert [c["value"] for c in counts] == [int(expected == "PASS"), int(expected == "DROP")]
    assert updated["results"] == ["ARCHIVE"]  # Keep W1 OLD/archive evidence.


def test_frozen_metrics_ticker_period_and_pagination(tmp_path):
    store = ReadStore(tmp_path / "read.db"); store.migrate()
    for identity, status, decision in [("a", "OK", "DROP"), ("b", "OK", "DROP"),
        ("c", "OK", "PASS"), ("d", "SKIPPED_SOURCE", None), ("e", "FAILED", None), ("f", None, None)]:
        seed(store, identity, status, decision)
    seed(store, "outside-ticker", "OK", "DROP", ticker="BE")
    seq = seed(store, "outside-day", "OK", "DROP", day="2026-09-28")
    frozen = view(seq)
    metrics = runtime_metrics_data(store, "MU", frozen)
    validate("RuntimeMetrics", metrics)
    assert metrics["w4_pass_cases"]["current"]["value"] == "1"  # PASS + W1 OLD.
    assert metrics["w4_drop_cases"]["current"]["value"] == "2"
    assert float(metrics["w4_pass_ratio"]["current"]["value"]) == pytest.approx(1 / 3)
    wider = runtime_metrics_data(store, "MU", view(seq, ["2026-09-28", "2026-09-29"]))
    assert wider["w4_drop_cases"]["current"]["value"] == "3"
    all_view = view(seq); all_view["wire"]["period"]["selected"] = "ALL"
    assert runtime_metrics_data(store, "MU", all_view)["w4_pass_ratio"]["current"]["value"] == "0.25"
    first = store.page("case", "MU", seq, result="W4_DROP", days=["2026-09-29"], limit=1)
    assert first[0]["id"] == "b"
    assert first[0]["data"]["results"] == ["ARCHIVE"]
    second = store.page("case", "MU", seq, result="W4_DROP", days=["2026-09-29"],
                        limit=1, after=(first[0]["sort"], first[0]["id"]))
    assert [r["id"] for r in second] == ["a"]
    later = seed(store, "b", "OK", "PASS")
    assert runtime_metrics_data(store, "MU", frozen)["w4_drop_cases"]["current"]["value"] == "2"
    assert runtime_metrics_data(store, "MU", view(later))["w4_drop_cases"]["current"]["value"] == "1"
    assert [r["id"] for r in store.page("case", "MU", seq, result="W4_DROP", days=["2026-09-29"])] == ["b", "a"]
    # Real endpoint validation and its existing cursor/view mechanism.
    token = store.save_token("developer", "test", {**frozen, "wire": {**frozen["wire"], "page": "RUNTIME", "ticker": "MU"}}, view=True, now=datetime.now(UTC))
    control = ControlRepository(RuntimeJournal(tmp_path / "runtime.db")); control.migrate()
    with TestClient(create_app(store=store, control=control, auth=OfflineAuth())) as client:
        headers = {"Authorization": "Bearer offline"}
        path = PREFIX + "/tickers/MU/runtime/cases"
        response = client.get(path, params=dict(view_id=token, result="W4_DROP", limit=1), headers=headers)
        assert response.status_code == 200, response.text
        page = response.json()["data"]["data"]
        assert [r["case_id"] for r in page["items"]] == ["b"]
        response = client.get(path, params=dict(view_id=token, result="W4_DROP", limit=1, cursor=page["next_cursor"]), headers=headers)
        assert response.status_code == 200, response.text
        assert [r["case_id"] for r in response.json()["data"]["data"]["items"]] == ["a"]


def test_zero_valid_and_zero_one_side_and_full_unchanged(tmp_path):
    store = ReadStore(tmp_path / "read.db"); store.migrate()
    seq = seed(store, "exempt", "SKIPPED_SOURCE", None)
    metrics = runtime_metrics_data(store, "MU", view(seq))
    for key in ("w4_pass_cases", "w4_drop_cases", "w4_pass_ratio"):
        assert metrics[key]["current"]["value"] is None
    seq = seed(store, "drop", "OK", "DROP")
    metrics = runtime_metrics_data(store, "MU", view(seq))
    assert metrics["w4_pass_cases"]["current"]["value"] == "0"
    assert metrics["w4_pass_ratio"]["current"]["value"] == "0"
    full = summary("full"); full.pop("running_mode")
    unchanged, counts = w4_projection(dict(version_pin=dict(running_mode="FULL"),
        w4_status="OK", w4_result=dict(decision="DROP")), full, "MU")
    assert unchanged == full and not counts and "w4_decision" not in unchanged
