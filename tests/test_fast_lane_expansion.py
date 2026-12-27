"""Fast qualification never creates a new publication or changes an admitted Case."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from doxagent.fast_sources import FAST_DISTRIBUTION, FAST_MATCH_REQUIRED
from doxagent.message_bus_v2.advanced_deduplication import Features
from doxagent.message_bus_v2.dispatch_store import DispatchStore, accept_target
from doxagent.message_bus_v2.live import LiveDeliveryWorker
from doxagent.message_bus_v2.massive_relevance import fast_hit, fast_proof
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService, TickerMonitoringTerms
from doxagent.message_bus_v2.publisher_deduplication import PublisherDeduplication
from doxagent.message_bus_v2.relevance import PreparedText, match_rules
from doxagent.message_bus_v2.schema import AcquisitionMode, RawMessageInput
from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
from doxagent.persistent_runtime_v2.message_content import prepare_message_inputs
from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope
from doxagent.settings import DoxAgentSettings
from doxagent.v2_control.monitoring_terms import MonitoringTermsControl
from scripts.ops.fast_lane_terms_20261228 import package
from tests import test_ibkr_channel_dedup
from tests.test_cross_source_live_dedup import capture, drain, publications
from tests.test_ibkr_channel_dedup import sdk_message
from tests.test_message_bus_monitoring_terms import _terms

pipeline = test_ibkr_channel_dedup.pipeline


def rules(word, field="all"):
    return {"en": {"groups": [{"id": "rule", "any": [{"literal": word, "field": field}]}]}}


def terms(full="Micron", fast="Issuer", field="all"):
    return TickerMonitoringTerms.model_validate(
        {
            **_terms().model_dump(),
            "massive_l2": rules(full),
            "massive_fastlane": rules(fast, field),
        }
    )


def test_write_preview_legacy_and_explicit_clear(pipeline):
    repo, _, _ = pipeline
    ctl = MonitoringTermsControl(repo.path)
    data = _terms().model_dump(mode="json", exclude={"ticker", "expected_revision", "massive_l2"})
    data["massive_fastlane"] = rules("Issuer")
    preview = ctl.validate_config("MU", data)
    assert preview["valid"]
    first = ctl.put_terms("MU", data, "tester", "new-first", ctl.get_terms("MU")["control_etag"])
    saved = first["configuration"]
    assert saved["massive_l2"] == saved["massive_fastlane"] == preview["normalized_massive_l2"]
    del data["massive_fastlane"]
    old = ctl.put_terms("MU", data, "tester", "old-edit", first["control_etag"])
    assert old["configuration"] == saved
    svc = MonitoringTermsService(repo)
    legacy = TickerMonitoringTerms.model_validate(dict(data, ticker="MU", expected_revision=2))
    assert svc.apply(legacy, actor="legacy") == 3
    assert svc.get("MU")[1].massive_fastlane == svc.get("MU")[1].massive_l2
    assert not ctl.validate_config("MU", dict(data, massive_fastlane=None))["valid"]
    assert not ctl.validate_config("MU", dict(data, massive_fastlane=rules("x" * 65536)))["valid"]
    edited = ctl.put_terms(
        "MU",
        dict(data, massive_fastlane=rules("Rival")),
        "tester",
        "change-only",
        ctl.get_terms("MU")["control_etag"],
    )
    assert edited["configuration"]["massive_l2"] == saved["massive_l2"]
    cleared = ctl.put_terms(
        "MU", dict(data, massive_fastlane={}), "tester", "clear-fast", edited["control_etag"]
    )
    assert not cleared["configuration"].get("massive_fastlane")
    assert cleared["configuration"]["massive_l2"] == saved["massive_l2"]


@pytest.mark.parametrize("first", ["broad", "direct", "pending"])
async def test_shared_ibkr_negative_cannot_block_direct(pipeline, first):
    repo, bus, _ = pipeline
    svc = MonitoringTermsService(repo)
    svc.apply(terms("never this full term", "Intel"), actor="fixture")
    broad, direct = "ibkr_broadtape_press", "ibkr_news"
    msg = sdk_message(title="Press Release: Intel reports earnings")
    if first == "direct":
        capture(pipeline, direct, msg)
        await drain(pipeline)
    rows = capture(pipeline, broad, msg)
    if first != "pending":
        await drain(pipeline)
    if first == "broad":
        with repo._connect() as db:
            assert DispatchStore.article(db, rows[0]["key"])["MU"]["state"] == "IRRELEVANT"
    if first != "direct":
        capture(pipeline, direct, msg)
    await drain(pipeline)
    assert len(publications(pipeline)) == 1
    source = SourceMessageEnvelope.from_stream_item(repo.read_stream("MU", after_offset=0)[0])
    assert source.source_id == direct
    frozen = prepare_message_inputs(
        {"mode": "REALTIME", "source": source.model_dump(mode="json")}, path=repo.path
    )
    assert frozen["fast_match"] == dict(
        ticker="MU", source_id=direct, hit=True, terms_revision=1, content_revision=1
    )
    updated = terms(fast="different").model_copy(update={"expected_revision": 1})
    worker = LiveDeliveryWorker(bus)
    live = bus.live_queue.repository
    row = live.deliveries("PUBLISHED")[0]
    m, s, b, found = worker._prepare(row)
    row["_fast_context"] = found, "en"
    prepared = live.prepare_publication(bus, row, s, b, m)
    svc.apply(updated, actor="fixture")
    with pytest.raises(RuntimeError, match="live_publication_terms_changed"):
        live.publish(prepared)
    assert prepare_message_inputs(frozen, path=repo.path) is frozen


def test_negative_not_resurrected_after_publication():
    old = dict(source_id="ibkr_broadtape_press", state="IRRELEVANT", raw_id="published")
    assert (
        accept_target(old, dict(source_id="ibkr_news"), direct=True, old_binding_enabled=True)
        is old
    )


@pytest.mark.parametrize("sid", sorted(FAST_MATCH_REQUIRED))
def test_final_summary_version_and_view(sid):
    definition = terms(fast="Issuer", field="summary")
    m = RawMessageInput(
        url="https://issuer.test/1",
        title="Micron",
        summary="Issuer",
        body="unrelated",
        raw_payload={},
    )
    raw = SimpleNamespace(
        ticker="MU",
        title=m.title,
        body=m.body,
        source_id=sid,
        binding_id="b",
        metadata={"content_evidence": {"summary": "Issuer"}},
    )
    src = SimpleNamespace(
        source_id=sid,
        delivery_mode="production",
        acquisition_mode=AcquisitionMode.MASSIVE_DISTRIBUTION,
    )
    row = {
        "_fast_context": ((2, definition), "en"),
        "_prepared_text": PreparedText(m),
        "terms_revision": 2,
        "binding_id": "b",
        "regex_result": True,
    }
    assert fast_proof(row, src, raw, m, 3)["content_revision"] == 3
    assert not fast_proof(row, src, raw, m.model_copy(update={"summary": "changed"}), 3)
    assert not fast_proof(dict(row, terms_revision=1), src, raw, m, 3)
    raw.metadata["content_evidence"]["summary"] = "superseded"
    assert not fast_proof(row, src, raw, m, 3)
    raw.metadata["content_evidence"]["summary"] = "Issuer"
    raw.body = "protected old complete text"
    assert not fast_proof(row, src, raw, m, 3)
    raw.source_id = "different"
    assert not fast_proof(row, src, raw, m, 3)


@pytest.mark.parametrize("full,fast", [(True, True), (True, False), (False, True), (False, False)])
def test_full_gate_and_direct_independence(full, fast):
    msg = RawMessageInput(
        url="https://issuer.test/1",
        title=("Micron " if full else "") + ("Issuer" if fast else "other"),
        raw_payload={},
    )
    for sid in FAST_MATCH_REQUIRED:
        assert fast_hit(terms(), "en", msg, distribution=sid in FAST_DISTRIBUTION) is (
            fast and (full or sid == "ibkr_news")
        )


def test_timeout_on_negative_condition_is_not_a_hit(monkeypatch):
    import doxagent.message_bus_v2.relevance as engine

    t = terms()
    group = t.massive_fastlane["en"].groups[0]
    group.none = [group.any[0].model_copy(update={"literal": "block"})]
    original = engine._match

    def match(term, view, *, strict=False):
        if term.literal == "block":
            assert strict
            raise TimeoutError()
        return original(term, view, strict=strict)

    monkeypatch.setattr(engine, "_match", match)
    assert not fast_hit(
        t,
        "en",
        RawMessageInput(url="https://issuer.test/1", title="Issuer", raw_payload={}),
        distribution=False,
    )


def test_exclusions_and_match_contract():
    settings = DoxAgentSettings(
        _env_file=None,
        DOXAGENT_FAST_LANE_ENABLED=True,
        DOXAGENT_FAST_LANE_TICKERS="MU",
        DOXAGENT_FAST_LANE_SOURCE_IDS="ibkr_news,sec_edgar",
    )
    cfg = FastLaneConfig.from_settings(settings)
    args = "MU", "ibkr_news", "LIGHTWEIGHT", "REALTIME"
    proof = dict(hit=True, source_id="ibkr_news", ticker="MU", content_revision=1, terms_revision=2)
    assert cfg.admits(*args, proof) and not cfg.admits(*args)
    assert not cfg.admits(*args, dict(proof, ticker="OTHER"))
    assert not cfg.admits(*args, dict(proof, content_revision=True))
    for invalid in ("null", "[]", '{"mu":["ibkr_news"]}', '{"MU":["typo"]}'):
        with pytest.raises(ValueError):
            FastLaneConfig.from_settings(
                settings.model_copy(update={"fast_lane_source_exclusions": invalid})
            )
    settings.fast_lane_source_exclusions = '{"MU":["ibkr_news"]}'
    cfg = FastLaneConfig.from_settings(settings)
    assert not cfg.admits(*args, proof)
    assert cfg.admits("MU", "sec_edgar", "LIGHTWEIGHT", "REALTIME")


@pytest.mark.parametrize("reverse", [False, True])
def test_ir_unknown_language_bridge_exact_release_only(reverse):
    title = "issuer signs contract"
    body = "issuer will pay $60 million. " * 40
    contact = " contacts ir contact investor@issuer.com source: issuer"
    wire = Features(
        ("MU", "production", "en", "public"),
        "access_newswire_massive",
        "",
        title,
        body.strip() + contact,
    )
    ir = replace(
        wire,
        source="corporate_ir_press_releases",
        bucket=("MU", "production", "", "public"),
        body=title
        + " "
        + body.strip()
        + contact.replace("investor@", "investor @")
        + " released december 23, 2026",
    )
    first, second = (ir, wire) if reverse else (wire, ir)
    engine = PublisherDeduplication(clock=lambda: 10)
    engine.remember(first, "rep", 10)
    assert engine.check(second)[0] == ("ir_wire", "rep")
    for changed in (
        "",
        second.body.replace("60", "61", 1),
        second.body.replace("will", "will not", 1),
        second.body + " new announcement",
    ):
        assert not engine.check(replace(second, body=changed))[0]
    for pos, value in enumerate(["OTHER", "test", "fr", "private"]):
        bucket = list(second.bucket)
        bucket[pos] = value
        assert not engine.check(replace(second, bucket=tuple(bucket)))[0]


def test_policy_scope_and_ambiguities():
    p = package()
    assert sum(bool(v.get("copy_massive_l2")) for v in p.values()) == 17
    for ticker, good, bad in [
        ("SNOW", "Snowflake Inc. reports results", "SNOW EXPECTED ON MONDAY"),
        ("INTC", "Intel announces new chips", "Competitive Intel announces study"),
        ("COHR", "Coherent Corp. shares", "Coherent Market Insights announces study"),
        ("MU", "Micron Technology", "one micron thick glass"),
        ("SMMT", "Summit Therapeutics", "Ivonescimab HARMONi PD-1/VEGF trial results"),
    ]:
        model = TickerMonitoringTerms.model_validate(
            {**_terms().model_dump(), "massive_fastlane": p[ticker]["rules"]}
        )
        for text, expected in [(good, True), (bad, False)]:
            msg = RawMessageInput(url="https://issuer.test/1", title=text, raw_payload={})
            assert match_rules(model.massive_fastlane, "en", msg) is expected


@pytest.mark.parametrize(
    "ticker,language,name,topic",
    [
        ("LAES", "es", "acciones de LAES", "QVault TPM"),
        ("LEU", "ko", "\uc13c\ud2b8\ub8e8\uc2a4", "HALEU"),
        ("LEU", "ru", "Centrus Energy", "HALEU"),
    ],
)
def test_language_specific_fast_identity_only(ticker, language, name, topic):
    ruleset = package()[ticker]["rules"]
    definition = TickerMonitoringTerms.model_validate(
        {**_terms().model_dump(), "massive_fastlane": ruleset}
    )
    assert language in definition.massive_fastlane
    for title, hit in [(name, True), (topic, False)]:
        msg = RawMessageInput(title=title, url="https://issuer.test/1", raw_payload={})
        assert match_rules(definition.massive_fastlane, language, msg) is hit


async def test_ibkr_upgrade_recomputes_before_claim_and_preserves_retries(pipeline):
    from tests.test_message_bus_v2_deduplication import BODY

    repo, _, _ = pipeline
    MonitoringTermsService(repo).apply(terms(fast="25 billion", field="body"), actor="fixture")
    message = sdk_message(body=None)
    forged = dict(
        hit=True, ticker="MU", content_revision=1, terms_revision=1, source_id="ibkr_news"
    )
    capture(
        pipeline,
        "ibkr_news",
        message.model_copy(update={"metadata": {**message.metadata, "fast_match_v1": forged}}),
    )
    await drain(pipeline)
    source = SourceMessageEnvelope.from_stream_item(repo.read_stream("MU", after_offset=0)[0])
    initial = {"mode": "REALTIME", "source": source.model_dump(mode="json")}
    assert "fast_match" not in prepare_message_inputs(initial, path=repo.path)
    capture(
        pipeline, "ibkr_news", sdk_message("DJ-RTA", body=BODY.replace("15 billion", "25 billion"))
    )
    await drain(pipeline)
    claim = prepare_message_inputs(initial, path=repo.path)
    assert claim["fast_match"] == dict(forged, content_revision=2)
    capture(pipeline, "ibkr_news", sdk_message("DJ-RTE", body=BODY))
    await drain(pipeline)
    latest = prepare_message_inputs(initial, path=repo.path)
    assert "fast_match" not in latest
    assert latest["message_content_revisions"] == {source.source_message_id: 3}
    assert prepare_message_inputs(claim, path=repo.path) is claim
    assert repo.latest_stream_offset("MU") == 1


def test_first_admission_freezes_route_despite_exclusion_or_switch(tmp_path):
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source

    service, journal, clock = light_runtime(tmp_path)
    source = _source().model_copy(
        update={
            "source_id": "ibkr_news",
            "binding_id": "MU:ibkr_news",
            "message_bus_event_time": clock[0],
        }
    )
    config = FastLaneConfig(True, frozenset({"MU"}), frozenset({"ibkr_news"}))
    service.fast_lane_config = config
    proof = dict(hit=True, ticker="MU", source_id="ibkr_news", terms_revision=9, content_revision=2)
    try:
        first = service.execute_message(source, fast_match=proof)
        assert first.frozen_inputs["fast_lane"]["match"] == proof
        service.fast_lane_config = replace(config, enabled=False)
        assert (
            service.execute_message(source).frozen_inputs["fast_lane"]
            == first.frozen_inputs["fast_lane"]
        )
        other = source.model_copy(
            update={"source_message_id": "second", "stream_item_id": "second"}
        )
        service.fast_lane_config = replace(config, exclusions=frozenset({("MU", "ibkr_news")}))
        ordinary = service.execute_message(other, fast_match=proof)
        assert not ordinary.frozen_inputs.get("fast_lane")
        service.fast_lane_config = config
        assert not service.execute_message(other, fast_match=proof).frozen_inputs.get("fast_lane")
    finally:
        service.close()


def test_shared_preparation_does_not_coalesce_branches_or_cache_errors(tmp_path):
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.w3_execution import W3Execution
    from doxagent.persistent_runtime_v2.w3_research_store import ENTRY
    from doxagent.running_mode import RunningMode

    journal = RuntimeJournal(tmp_path / "r.db")
    journal.set("execution", "active", "bundle")
    calls = []
    pins = []
    parent = ["thread"]

    def configure(case, template):
        branch = case.frozen_inputs.get("fast_lane_branch")
        calls.append(branch)
        return {"ready": not (branch == "A" and calls.count("A") == 1)}

    def snapshot(ticker):
        pins.append(ticker)
        return SimpleNamespace(
            running_mode=RunningMode.LIGHTWEIGHT,
            event_library_root="events",
            document1_run_id="d1",
            document2_run_id=None,
            index=SimpleNamespace(version=1),
            projection=None,
        )

    bundle = dict(assets={"w3/trade.md": "public"}, contracts={"w3_entry_version": ENTRY})
    agent = SimpleNamespace(
        environment=SimpleNamespace(mode="PRODUCTION", web_search_mode="live"),
        prepare_public_assets=lambda case: None,
        configure_ready=configure,
    )
    service = SimpleNamespace(
        journal=journal,
        _w3_agent=agent,
        coordinator=None,
        execution_bundles=SimpleNamespace(get=lambda key: bundle),
        input_snapshot_loader=snapshot,
        fast_lane_config=FastLaneConfig(True, frozenset({"MU", "INTC"})),
    )
    execution = W3Execution(service)
    execution.registry.template = lambda *args: ({"thread_id": parent[0], "status": "READY"}, False)
    for ticker in ["MU", "INTC", "MU"]:
        execution.prepare_public(ticker)
    assert pins == ["MU", "INTC", "MU"]
    assert calls == [None, "A", "B", "A"]
    parent[0] = "new-parent"
    execution.prepare_public("MU")
    assert calls[-3:] == [None, "A", "B"]
