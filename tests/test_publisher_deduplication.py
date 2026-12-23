"""Shared publication scopes, weak PRN locators and actual commit boundaries."""

from dataclasses import replace
from time import time

import pytest
from rapidfuzz.fuzz import ratio

from doxagent.message_bus_v2.advanced_deduplication import AdvancedDeduplication
from doxagent.message_bus_v2.publisher_deduplication import PublisherDeduplication
from tests.test_nwd_dedup import EN, PR, SLUG, ZH, incoming, source


def test_publication_scope_is_ticker_mode_and_rights_not_global_family():
    engine = PublisherDeduplication()
    first = incoming(EN, links=[EN, ZH]).model_copy(update={"ticker": "MU"})
    f = engine.features(first, source())
    engine.remember(f, "mu", time())
    translated = incoming(ZH, "zh-Hans", [EN, ZH], "Translation", "Different text")
    for ticker in ["MU", "INTC", "NWD"]:
        other = engine.features(translated.model_copy(update={"ticker": ticker}), source())
        assert bool(engine.check(other)[0]) == (ticker == "MU")
    assert not PublisherDeduplication().check(f)[0]  # NWD's separately owned engine.
    for bucket in [("MU", "test", "en", "public"), ("MU", "production", "en", "private")]:
        assert engine.check(replace(f, bucket=bucket))[0] is None


def prn(index, body):
    return incoming(
        PR + SLUG + f"-{302973770 + index}.html", title="Example announces collaboration", body=body
    )


@pytest.mark.parametrize("delta", ["number", "negation", "new_paragraph"])
@pytest.mark.parametrize("declared", [False, True])
def test_same_prn_slug_and_title_does_not_erase_new_material(delta, declared):
    text = "CHENGDU, China, Dec. 22, 2026 /PRNewswire/ -- The trial met the primary endpoint. "
    text += "The contract is worth $100 million. " + "Business background remains unchanged. " * 80
    update = {
        "number": text.replace("$100", "$500"),
        "negation": text.replace("met the", "did not meet the"),
        "new_paragraph": text + "\n\nThe FDA has placed the program on a clinical hold.",
    }[delta]
    engine = PublisherDeduplication()
    f = engine.features(prn(1, text), source("prnewswire_massive"))
    second = engine.features(prn(2, update), source("synoptic_prnewswire"))
    if declared:
        f = replace(f, releases=(f.release, second.release))
        second = replace(second, releases=f.releases)
    assert ratio(f.body, second.body) > 95
    engine.remember(f, "first", time())
    assert engine.check(second)[0] is None
    engine.remember(second, "second", time())
    assert engine.check(f)[0]  # The older version still has its own representative.
    old = AdvancedDeduplication()
    old.remember(f, "first", time())
    assert old.check(second)[0]  # An exact-title/95% fallback must not defeat the fix.


def test_same_prn_regional_announcement_ignores_dateline_and_trailing_profile():
    core = "CHENGDU, China, Dec. 22, 2026 /PRNewswire/ -- A $100 million agreement was signed."
    engine = PublisherDeduplication(body_bytes=0)
    first = engine.features(prn(1, core + "\n\nAbout Example Inc.\nOld company profile."), source())
    second = engine.features(
        prn(2, core.replace("22,", "23,") + "\n\nAbout Example Inc.\nUpdated profile."), source()
    )
    engine.remember(first, "first", time())
    assert engine.body_bytes == 0
    assert engine.check(second)[0] == ("publisher_body", "first")
    # Hints alone are insufficient when complete body evidence is absent.
    empty = replace(second, body_key="", body="")
    assert engine.check(empty)[0] is None


def test_about_agreement_is_main_text_not_an_issuer_profile():
    first = prn(1, "New contract announced.\n\nAbout the Agreement\nTerms are $100 million.")
    second = prn(2, first.body.replace("$100", "$500"))
    engine = PublisherDeduplication()
    engine.remember(engine.features(first, source()), "first", time())
    assert engine.check(engine.features(second, source()))[0] is None


def test_source_word_in_main_text_is_not_a_footer():
    first = prn(1, "The source data shows $100 million.\n\nSOURCE Example Inc.")
    second = prn(2, first.body.replace("$100", "$500"))
    engine = PublisherDeduplication()
    engine.remember(engine.features(first, source()), "first", time())
    assert engine.check(engine.features(second, source()))[0] is None


async def test_live_two_tickers_keep_their_publications_and_restart_aliases(tmp_path):
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from doxagent.message_bus_v2.schema import UpdateActor, utc_now
    from tests.test_content_enrichment_hub import _GovernedExtractor, _setup
    from tests.test_message_bus_v2_deduplication import BODY

    repo, bus, _, _ = _setup(tmp_path)
    bus.start_ticker("INTC")
    bus.live_queue = LiveQueue(bus)

    class Extractor(_GovernedExtractor):
        async def extract(self, record):
            r = await super().extract(record)
            return replace(
                r, content=BODY, diagnostics={**r.diagnostics, "publisher_release_urls": [EN, ZH]}
            )

    hub = ContentEnrichmentHub(repo, bus, extractor=Extractor())
    worker = LiveDeliveryWorker(bus)
    for i, (sid, url) in enumerate([("finnhub_company_news", EN), ("benzinga_news", ZH)]):
        src = bus.require_source(sid)
        targets = []
        for ticker in ["MU", "INTC"]:
            if i == 0 and ticker == "INTC":
                continue  # This ticker first becomes eligible on the later source.
            parameters = (
                {"search_terms": ["Micron"]}
                if "search_terms" in src.parameter_schema.get("properties", {})
                else {}
            )
            b = bus.configure_binding(
                ticker=ticker,
                source_id=sid,
                source_parameters=parameters,
                actor=UpdateActor.SYSTEM,
            )
            targets.append((b.binding_id, ticker, 0))
        m = incoming(
            url,
            "en" if i == 0 else "zh-Hans",
            [EN, ZH],
            "Micron announcement" if i == 0 else "Micron translation",
            BODY,
        )
        rows = worker.repository.prepare_input(
            src, targets, [m], observed_at=utc_now().isoformat(), unit="HEAD"
        )
        worker.repository.accept(rows)
        await hub.run_once()
        await worker.run_available()
        repo.advanced_dedup = PublisherDeduplication()  # Cold recovery between copies.
    assert len(repo.read_stream("MU")) == len(repo.read_stream("INTC")) == 1
    await hub.close()


async def test_live_incremental_same_slug_survives_into_a_new_fast_case(tmp_path):
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from doxagent.message_bus_v2.schema import utc_now
    from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
    from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope
    from tests.test_content_enrichment_hub import _GovernedExtractor, _setup
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_message_bus_v2_deduplication import BODY

    repo, bus, src, binding = _setup(tmp_path)
    bus.live_queue = LiveQueue(bus)
    bodies = {
        PR + SLUG + "-302973771.html": BODY,
        PR + SLUG + "-302973861.html": BODY.replace("15 billion", "50 billion"),
    }

    class Extractor(_GovernedExtractor):
        async def extract(self, record):
            result = await super().extract(record)
            return replace(result, content=bodies[record.url])

    hub = ContentEnrichmentHub(repo, bus, extractor=Extractor())
    worker = LiveDeliveryWorker(bus)
    for url, body in bodies.items():
        m = incoming(url, title="Micron announces investment", body=body)
        rows = worker.repository.prepare_input(
            src,
            [(binding.binding_id, "MU", 0)],
            [m],
            observed_at=utc_now().isoformat(),
            unit="HEAD",
        )
        worker.repository.accept(rows)
        await hub.run_once()
        await worker.run_available()
    streams = repo.read_stream("MU")
    assert len(streams) == 2
    service, journal, clock = light_runtime(tmp_path / "runtime")
    try:
        service.fast_lane_config = FastLaneConfig(False)
        first = SourceMessageEnvelope.from_stream_item(streams[0])
        old = service.execute_message(first, mode="REALTIME", phase="W4")
        service.fast_lane_config = FastLaneConfig(
            True, frozenset({"MU"}), frozenset({src.source_id})
        )
        second = SourceMessageEnvelope.from_stream_item(streams[1])
        new = service.execute_message(second, mode="REALTIME", phase="W4")
        assert old.case_id != new.case_id
        assert not old.frozen_inputs.get("fast_lane") and new.frozen_inputs["fast_lane"]
    finally:
        service.close()
        await hub.close()


@pytest.mark.parametrize("fast_first", [False, True])
def test_case_admission_keeps_frozen_workflow_and_new_disclosure_can_use_fast(tmp_path, fast_first):
    from doxagent.persistent_runtime_v2.fast_lane import FastLaneConfig
    from tests.test_lightweight_runtime import light_runtime
    from tests.test_persistent_runtime_v2 import _source

    service, journal, clock = light_runtime(tmp_path)
    first = _source().model_copy(update={"message_bus_event_time": clock[0]})

    def config(enabled):
        return FastLaneConfig(
            enabled, frozenset({first.snapshot.ticker}), frozenset({first.source_id})
        )

    service.fast_lane_config = config(fast_first)
    try:
        original = service.execute_message(first, mode="REALTIME", phase="W4")
        service.fast_lane_config = config(not fast_first)
        duplicate = service.execute_message(first, mode="REALTIME", phase="W4")
        assert duplicate.case_id == original.case_id
        assert bool(duplicate.frozen_inputs.get("fast_lane")) == fast_first
        independent = first.model_copy(
            update={"source_message_id": first.source_message_id + ":new-release"}
        )
        next_case = service.execute_message(independent, mode="REALTIME", phase="W4")
        assert next_case.case_id != original.case_id
        assert bool(next_case.frozen_inputs.get("fast_lane")) != fast_first
    finally:
        service.close()
