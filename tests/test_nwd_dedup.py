"""Publisher language identity, committed-only matching and ordinary isolation."""

from dataclasses import replace
from time import time
from types import SimpleNamespace

from lxml import html

from doxagent.content_enrichment.release_links import release_key, release_links
from doxagent.message_bus_v2.advanced_deduplication import AdvancedDeduplication
from doxagent.nwd.dedup import NwdDeduplication
from tests.test_nwd import message, reconcile, repository, securities

BW = "https://www.businesswire.com/news/home/"
EN = BW + "20261222018389/en/SLB-Begins-Three-Year-Well-Intervention-Program-in-Venezuela"
ZH = BW + "20261222655053/zh-CN"
DE = BW + "20261222015622/de"
PR = "https://www.prnewswire.com/news-releases/"
SLUG = (
    "hitgen-enters-into-strategic-multi-target-collaboration-with-pfizer-"
    "to-advance-induced-proximity-therapeutics"
)


def source(sid="businesswire_massive"):
    return SimpleNamespace(source_id=sid, advanced_dedup_enabled=True, delivery_mode="production")


def incoming(url, lang="en", links=(), title="Distinct first title", body="Distinct first body"):
    return message().model_copy(
        update={
            "ticker": "NWD",
            "url": url,
            "title": title,
            "body": body,
            "metadata": {
                "language": lang,
                "content_evidence": {"kind": "FULL"},
                "media_enrichment": {"publisher_release_urls": list(links)},
            },
        }
    )


def test_only_article_bound_head_language_links():
    root = html.fromstring(
        f'<html><head><link rel="alternate" hreflang="en" href="{EN}">'
        '<link rel="alternate" hreflang="de" href="https://evil.test/news">'
        '</head><body><a href="https://www.businesswire.com/news/home/999/en">'
        "Related news</a></body></html>"
    )
    assert release_links(root, ZH) == [ZH, EN]
    assert release_links(root, "https://evil.test/article") == []
    for invalid in [
        None,
        {},
        "https://businesswire.com.evil.test/news/home/123/en",
        "https://www.prnewswire.com/latest-news",
        "x" * 3000,
    ]:
        assert release_key(invalid) == ("", "")


def test_translation_matches_old_committed_url_without_changing_ordinary_language_rules():
    first = incoming(EN)
    translated = incoming(
        ZH, "zh-Hans", [ZH, EN, DE], "Translated title", "Completely different text"
    )
    nwd, ordinary = NwdDeduplication(), AdvancedDeduplication()
    for engine in (nwd, ordinary):
        engine.remember(engine.features(first, source()), "accepted", time())
    assert nwd.check(nwd.features(translated, source()))[0] == ("publisher_release", "accepted")
    assert ordinary.check(ordinary.features(translated, source()))[0] is None
    # The first translation can win; no English arrival is required.
    reverse = NwdDeduplication()
    reverse.remember(reverse.features(translated, source()), "first-translation", time())
    assert reverse.check(reverse.features(first, source()))[0][1] == "first-translation"


def test_prn_regional_ids_and_cross_source_translation():
    first = incoming(PR + SLUG + "-302973861.html")
    de = PR + "hitgen-geht-strategische-multi-target-kooperation-mit-pfizer-ein-302973975.html"
    translated = incoming(
        de, "de", [de, PR + SLUG + "-302973861.html"], "German title", "German body"
    )
    engine = NwdDeduplication()
    engine.remember(engine.features(first, source("synoptic_prnewswire")), "first", time())
    assert engine.check(engine.features(translated, source("prnewswire_massive")))[0] == (
        "publisher_release",
        "first",
    )


def test_normal_body_matching_remains_available_with_or_without_publisher_links():
    engine = NwdDeduplication()
    first = incoming(EN, links=[EN, ZH])
    engine.remember(engine.features(first, source()), "first", time())
    other = incoming("https://www.globenewswire.com/news-release/other", title="Other title")
    assert engine.check(engine.features(other, source("globenewswire_massive")))[0] == (
        "body",
        "first",
    )


def test_scope_updates_expiry_capacity_and_disable_are_bounded():
    engine = NwdDeduplication(ttl=10, ticker_cap=2)
    first = engine.features(incoming(EN, links=[EN, ZH]), source())
    assert engine.check(first)[0] is None  # Merely checking never commits an identity.
    engine.remember(first, "first", time())
    for bucket in [
        ("MU", "production", "en", "public"),
        ("NWD", "test", "en", "public"),
        ("NWD", "production", "en", "restricted"),
    ]:
        assert engine.check(replace(first, bucket=bucket, title="", body=""))[0] is None
    update = incoming(BW + "20261223000001/en/New-Contract", title="New contract", body="New facts")
    assert engine.check(engine.features(update, source()))[0] is None
    assert engine.check(first, now=time() + 11)[0] is None
    assert not engine.release_ids and not engine.release_keys
    for i in range(5):
        f = engine.features(incoming(BW + f"{i}/en/new-{i}", title=str(i)), source())
        engine.remember(f, str(i), time())
    assert len(engine.records) == len(engine.release_keys) == len(engine.release_ids) == 2
    engine.configure([SimpleNamespace(source_id=source().source_id, advanced_dedup_enabled=False)])
    assert not engine.release_ids and not engine.release_keys


async def test_real_nwd_publication_restart_and_concurrent_prepare(tmp_path):
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from doxagent.message_bus_v2.schema import utc_now
    from tests.test_content_enrichment_hub import _GovernedExtractor, _setup

    repo, bus, _, _ = _setup(tmp_path)
    r = repository(tmp_path)
    reconcile(r, repo, r.config())
    repo._nwd_securities = securities()
    bus.live_queue = LiveQueue(bus)
    live, worker = bus.live_queue.repository, LiveDeliveryWorker(bus)
    src = bus.require_source("businesswire_massive").model_copy(
        update={"delivery_mode": "production"}
    )
    repo.save_source(src)
    binding = repo.get_binding("NWD:" + src.source_id)

    class Extractor(_GovernedExtractor):
        async def extract(self, record):
            result = await super().extract(record)
            return replace(
                result, diagnostics={**result.diagnostics, "publisher_release_urls": [EN, ZH]}
            )

    hub = ContentEnrichmentHub(repo, bus, extractor=Extractor())
    prepared = []
    for index, (url, lang) in enumerate([(EN, "en"), (ZH, "zh-Hans")]):
        m = message().model_copy(
            update={
                "url": url,
                "title": f"Micron announces agreement {index}",
                "body": f"Micron Technology announces contract {index}. " * 20,
                "metadata": {
                    **message().metadata,
                    "language": lang,
                    "media_enrichment": {"publisher_release_urls": [EN, ZH]},
                },
            }
        )
        rows = live.prepare_input(
            src,
            [(binding.binding_id, "NWD", 0)],
            [m],
            observed_at=utc_now().isoformat(),
            unit="HEAD",
        )
        live.accept(rows)
    await hub.run_once()
    for row in live.deliveries("PENDING"):
        m, s, b, _ = worker._prepare(row)
        prepared.append(live.prepare_publication(bus, row, s, b, m))
    assert len(prepared) == 2
    assert live.publish(prepared[0]) is not False
    assert live.publish(prepared[1]) is False  # Epoch race requires a fresh check.
    row = prepared[1]["row"]
    # Simulate a process restart: cold warm reads only existing bounded stream metadata.
    repo._nwd_dedup = NwdDeduplication(body_bytes=4 * 1024 * 1024)
    m, s, b, _ = worker._prepare(row)
    duplicate = live.prepare_publication(bus, row, s, b, m)
    assert duplicate["advanced_hit"][0] == "publisher_release"
    live.publish(duplicate)
    assert len(repo.read_stream("NWD")) == 1
    assert not repo.advanced_dedup.records
    await hub.close()


async def test_recent_wire_assembly_is_shared_by_nwd_broadtape(tmp_path):
    import asyncio

    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from doxagent.message_bus_v2.schema import utc_now
    from doxagent.nwd.service import NwdService
    from tests.test_content_enrichment_hub import _setup
    from tests.test_cross_source_live_dedup import Extractor
    from tests.test_ibkr_channel_dedup import adapter_result, sdk_message
    from tests.test_nwd import FakeModels

    repo, bus, _, _ = _setup(tmp_path)
    r = repository(tmp_path)
    reconcile(r, repo, r.config())
    bus.live_queue = LiveQueue(bus)
    live = bus.live_queue.repository
    source = bus.require_source("ibkr_broadtape_press").model_copy(
        update={"delivery_mode": "production"}
    )
    repo.save_source(source)
    repo._nwd_securities = securities()
    outputs = []
    received = utc_now()
    stamp = received.replace(second=0, microsecond=0)
    for code in ("DJ-N", "DJ-RT"):
        m = sdk_message(code, title="Press Release: Micron announces supply agreement")
        # Native SDK input has row.time but no publisher page.
        m = adapter_result(
            dict(
                m.raw_payload,
                time=int(stamp.timestamp() * 1000),
                callback_at=received.isoformat(),
                transport="tick_292",
            )
        ).messages[0]
        assert m.published_at == stamp
        batch = live.prepare_input(
            source,
            [("NWD:ibkr_broadtape_press", "NWD", 0)],
            [m],
            observed_at=utc_now().isoformat(),
            unit="HEAD",
        )
        live.accept(batch)
        outputs.extend(batch)
    assert (
        len({live.load(row["ref"])["metadata"]["wire_material"]["identity"] for row in outputs})
        == 1
    )
    with repo._connect() as db:
        assert db.execute("SELECT count(*) FROM wire_story_inputs").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM live_articles").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM live_dispatch_batches").fetchone()[0] == 1

    extractor = Extractor()
    hub = ContentEnrichmentHub(repo, bus, extractor=extractor)
    service = NwdService(r, bus, FakeModels())
    try:
        await hub.run_once()
        await LiveDeliveryWorker(bus).run_available()
        assert not extractor.calls
        items = repo.read_stream("NWD")
        assert len(items) == 1
        clock = items[0].members[0].metadata["nwd"]["publication"]
        assert clock["evidence"] == "provider_clock" and clock["precision"] == "minute"
        service.models.gate.set()
        await service.tick()
        await asyncio.gather(*list(service.active.values()))
        assert len(service.models.started) == 1
        case = r.detail(service.models.started[0])
        assert case["publication"] == clock and case["status"] == "INTENT_RECORDED"
    finally:
        await service.close()
        await hub.close()
