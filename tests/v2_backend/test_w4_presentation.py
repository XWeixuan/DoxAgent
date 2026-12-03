"""W4 presentation reuses Case evidence and revision-aware graph accounting."""
import json

import pytest

from doxagent.api_v2.case_detail import w4_detail
from doxagent.api_v2.case_evidence import CaseEvidence
from doxagent.api_v2.dto import validate
from doxagent.api_v2.overview import graph_cases_metric
from doxagent.v2_read.graph import project
from doxagent.v2_read.repository import ReadStore


def turn(node, identity):
    return dict(kind="attempt", ticker="MU", id=identity + node, parent=identity,
                route=node, data=dict(node_id=node, round="R1", status="SUCCEEDED",
                timing=dict(first_started_at=dict(value="2026-09-08T12:00:00Z"),
                            completed_at=dict(value="2026-09-08T12:00:02Z"))))


@pytest.mark.parametrize("status,decision,entered", [
    ("OK", "DROP", False), ("OK", "PASS", False),
    ("OK", "PASS", True), ("SKIPPED_SOURCE", None, True),
    ("FAILED", None, True), (None, None, True),
])
def test_graph_routes_and_actual_w3_kpi(tmp_path, status, decision, entered):
    store = ReadStore(tmp_path / "read.db"); store.migrate()
    native = dict(w4_status=status, w4_result=dict(decision=decision) if decision else None,
                  w1_final=dict(result="NEW" if entered or decision == "DROP" else "OLD"))
    summary = dict(case_id="case", results=["ARCHIVE"], first_round_shape="W1_ONLY",
                   initial_route="W3" if entered else "ARCHIVE", w3_status="RESOLVED" if entered else None,
                   status="COMPLETED", semantic_day="2026-09-08", received_at="2026-09-08T12:00:00Z")
    records = [dict(kind="native:runtime_v2_cases", ticker="MU", id="case", data=native), turn("W1", "case")]
    if status in {"OK", "FAILED"}: records.append(turn("W4", "case"))
    if entered: records.extend([turn("W3", "case"), turn("W3", "case-branch") | {"parent": "case"}])
    store.ingest("fixture", "seed", records)
    graph, counts = project(store, "MU", summary, [])
    seq = store.ingest("fixture", "graph", graph, contributions=counts)
    membership = store.get("graph_case", "MU", "case")
    edges = set(map(tuple, membership["edges"]))
    assert ("W3" in membership["nodes"]) == entered
    assert (("SOURCE", "W4") in edges) == bool(status)
    if decision == "DROP": assert ("W4", "ARCHIVE") in edges and ("W1", "W3") not in edges
    if status == "SKIPPED_SOURCE":
        assert not store.page("attempt", "MU", seq, parent="case", route="W4")
    view = dict(seq=seq, tickers=["MU"], wire=dict(period=dict(
        current=dict(trading_days=["2026-09-08"]), previous=None)))
    # Coverage absent: positive evidence is shown; an unproven zero stays unrecorded.
    metric = graph_cases_metric(store, view, "W3", "w3_entered")
    assert metric["current"]["value"] == ("1" if entered else None)
    # Reprojection is idempotent and a dual-branch Case contributes only one.
    graph, counts = project(store, "MU", summary, [])
    seq2 = store.ingest("fixture", "graph-again", graph, contributions=counts)
    assert graph_cases_metric(store, {**view, "seq": seq2}, "W3", "w3_entered")["current"] == metric["current"]
    validate("NodeId", "W4")


@pytest.mark.parametrize("status", ["OK", "FAILED", "SKIPPED_SOURCE", None])
def test_detail_reads_small_fields_and_never_fabricates_pass(tmp_path, status, monkeypatch):
    from doxagent.v2_read.content_files import ContentFiles
    store = ReadStore(tmp_path / "read.db"); store.migrate()
    raw = dict(w4_status=status, w4_result=dict(decision="DROP", reason="ordinary commentary") if status == "OK" else None,
               w4_error="timeout" if status == "FAILED" else None,
               w4_exemption=dict(policy="v1", source_id="corporate_ir_press_releases", basis="explicit") if status == "SKIPPED_SOURCE" else None,
               frozen_inputs=dict(w4_enabled=True, history="x" * 200000))
    seq = store.ingest("fixture", "case", [dict(kind="native:runtime_v2_cases", ticker="MU", id="case", data=raw)])
    monkeypatch.setattr(ContentFiles, "read", lambda *a: pytest.fail("opened frozen article/history"))
    reader = CaseEvidence(store, "MU", "case", seq)
    fields = reader.fields("native:runtime_v2_cases", "case", ["w4_status", "w4_result", "w4_error", "w4_exemption", "frozen_inputs.w4_enabled"])
    page = dict(items=[], has_more=False, next_cursor=None, snapshot_id="view", limit=20)
    detail = w4_detail(reader, fields, [], lambda *a: page)
    validate("W4Detail", detail)
    assert detail["status"] == (status or "PENDING")
    assert detail["decision"] == ("DROP" if status == "OK" else None)
    assert [r["round"] for r in detail["rounds"]] == ["R1"]
    assert w4_detail(reader, {}, [], lambda *a: page) is None


def test_w3_kpi_respects_period_ticker_and_frozen_revision(tmp_path):
    store = ReadStore(tmp_path / "read.db"); store.migrate()
    proof = dict(kind="capture_coverage", ticker="", id="runtime", data=dict(complete=True,
        started_at="2026-09-01T00:00:00Z", end_at="2026-10-01T00:00:00Z",
        tables_json=json.dumps(["runtime_v2_cases", "runtime_v2_w3_cases"])))
    counts = [dict(metric="graph_cases", ticker=t, entity=i, day=d, value=1, dimensions=dict(node="W3"))
              for t, i, d in [("MU", "a", "2026-09-08"), ("MU", "prior", "2026-09-07"), ("BE", "other", "2026-09-08")]]
    seq = store.ingest("fixture", "seed", [proof], contributions=counts)
    view = dict(seq=seq, tickers=["MU"], wire=dict(period=dict(current=dict(trading_days=["2026-09-08"]), previous=dict(trading_days=["2026-09-07"]))))
    assert graph_cases_metric(store, view, "W3", "w3_entered")["current"]["value"] == "1"

    later = store.ingest("fixture", "revision", [], contributions=[{**counts[0], "value": 0}])
    assert graph_cases_metric(store, {**view, "seq": later}, "W3", "w3_entered")["current"]["value"] == "0"
    assert graph_cases_metric(store, view, "W3", "w3_entered")["current"]["value"] == "1"


def test_queued_w3_route_without_execution_is_not_counted(tmp_path):
    store = ReadStore(tmp_path / "read.db"); store.migrate()
    summary = dict(case_id="queued", results=[], first_round_shape="W1_ONLY",
        initial_route="W3", w3_status="PENDING", status="PENDING_W3",
        semantic_day="2026-09-08", received_at="2026-09-08T12:00:00Z")
    native = dict(w4_status="OK", w4_result=dict(decision="PASS"))
    records, counts = project(store, "MU", summary, [
        dict(kind="native:runtime_v2_cases", ticker="MU", id="queued", data=native),
        turn("W1", "queued"), turn("W4", "queued")])
    assert next(r["data"] for r in records if r["kind"] == "graph_case")["nodes"] == ["SOURCE", "W1", "W4"]
