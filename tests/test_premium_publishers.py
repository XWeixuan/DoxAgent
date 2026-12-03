import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from doxagent.content_enrichment.native import native_article
from doxagent.message_bus_v2.newswire_sources import endpoint_units
from doxagent.message_bus_v2.premium_publishers import (
    SOURCES,
    canonical_url,
    initial_sources,
    parse_feed,
    poll,
    public_body,
    subscriber_headers,
)
from doxagent.message_bus_v2.technology_sources import Capture
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord, MediaExtractionResult

ROOT = Path(__file__).parent / "fixtures/premium_publishers"
NOW = datetime(2026, 12, 2, 14, tzinfo=UTC)


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def definition(sid):
    return next(s for s in initial_sources() if s.source_id == sid)


def context(sid, checkpoint=None):
    return SimpleNamespace(
        source=definition(sid), checkpoint=checkpoint or {}, requested_at=NOW, force_refresh=False
    )


def test_two_global_massive_units_not_ticker_polling_and_disabled_until_auth():
    from doxagent.message_bus_v2.massive_relevance import uses_massive_rules

    for s in initial_sources():
        assert s.acquisition_mode.value == "massive_distribution" and not s.enabled
        assert s.delivery_mode == "production" and s.distribution_policy.require_complete_body
        assert not s.distribution_policy.jev_enabled
        assert s.default_polling_config.target_interval_seconds == 20
        assert endpoint_units(s) == ["WIRE:all"]
        assert uses_massive_rules(s.model_copy(update={"delivery_mode": "test"}))


def test_release_preserves_running_ir_endpoint_interval_override():
    from doxagent.message_bus_v2.polling_cadence import unit_interval

    source = SimpleNamespace(
        source_id="corporate_ir_press_releases",
        default_parameters={"endpoint_intervals": {"intc.press": 5}},
    )
    assert unit_interval(source, "IR:intc.press", 20) == 5
    assert unit_interval(source, "TAIL:IR:intc.press", 20) == 20


def test_registration_is_idempotent_without_enabling_or_binding_tickers(tmp_path):
    from scripts.ops.configure_premium_publishers import configure
    from tests.test_content_enrichment_hub import _setup

    repo, bus, _, _ = _setup(tmp_path)
    first = configure(bus)
    assert first == configure(bus)
    assert set(first) == set(SOURCES)
    assert all(not row["enabled"] and row["bindings"] == 0 for row in first.values())


def test_information_both_briefing_and_original_ids_and_distinct_update_time():
    rows = parse_feed("the_information_massive", read("information.xml"), NOW)
    assert (
        len(rows) == 3
        and any("/briefings/" in m.url for m in rows)
        and any("/articles/" in m.url for m in rows)
    )
    assert rows[0].source_item_key.endswith("Briefing/18498")
    assert rows[0].published_at.hour == 2 and "08:46" in rows[0].raw_payload["updated_at"]
    assert all(m.body is None for m in rows)
    # Even a very long public excerpt cannot satisfy native/full BODY.
    assert all(native_article(m) is None for m in rows)


def test_ft_syndication_query_and_canonical_page_share_identity():
    rows = parse_feed("financial_times_massive", read("ft.xml"), NOW)
    assert len(rows) == 3 and all("?syn" not in m.url for m in rows)
    assert rows[0].url == canonical_url("financial_times_massive", rows[0].url + "?other=2")
    assert all(m.publication_time_basis == "EXACT" for m in rows)


def test_ft_report_collection_does_not_fail_actual_articles_and_is_audited():
    xml = read("ft.xml").replace(
        "</channel>",
        """<item><title>FT Wealth: December</title>
        <link>https://www.ft.com/reports/wealth?syn-25a6b1a6=1</link></item></channel>""",
    )
    stats = {}
    rows = parse_feed("financial_times_massive", xml, NOW, diagnostics=stats)
    assert len(rows) == 3
    assert stats["non_article_entries"] == [
        {"url": "https://www.ft.com/reports/wealth", "kind": "report_collection"}
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/content/00000000-0000-0000-0000-000000000000",
        "https://www.ft.com/markets",
        "http://www.ft.com/content/00000000-0000-0000-0000-000000000000",
    ],
)
def test_bad_article_identity_rejected(url):
    with pytest.raises(ValueError):
        canonical_url("financial_times_massive", url)


def test_subscriber_native_is_validated_but_truncated_and_tampered_are_rejected():
    rows = parse_feed("the_information_massive", read("information.xml"), NOW, authenticated=True)
    assert native_article(rows[0]) is None
    complete = native_article(rows[1])
    assert complete and len(complete.text) > 800
    assert complete.method == "native_subscriber_feed"
    broken = rows[1].model_copy(deep=True)
    broken.raw_payload["feed_html"] += "<p>Different text.</p>"
    assert native_article(broken) is None


def test_basic_auth_is_private_and_missing_credentials_fail(monkeypatch, tmp_path):
    monkeypatch.delenv("DOXAGENT_THE_INFORMATION_RSS_AUTH_FILE", raising=False)
    with pytest.raises(ValueError, match="CREDENTIALS_MISSING"):
        subscriber_headers()
    p = tmp_path / "private.json"
    p.write_text(
        json.dumps({"username": "test@example.invalid", "password": "not-a-real-password"})
    )
    monkeypatch.setenv("DOXAGENT_THE_INFORMATION_RSS_AUTH_FILE", str(p))
    assert subscriber_headers()["Authorization"].startswith("Basic ")
    assert "not-a-real-password" not in json.dumps(
        [s.model_dump(mode="json") for s in initial_sources()]
    )


async def test_real_adapter_response_contract_and_conditional_validation():
    from doxagent.message_bus_v2.newswire_sources import NewswireAdapter
    from doxagent.message_bus_v2.poll_trace import REQUESTS

    @asynccontextmanager
    async def permit():
        yield

    engine = NewswireAdapter()
    engine.curl = SimpleNamespace(
        request=AsyncMock(
            return_value=SimpleNamespace(
                status_code=200, content=read("ft.xml").encode(), headers={}
            )
        )
    )
    ctx = context("financial_times_massive")
    ctx.request_permit = permit
    token = REQUESTS.set([])
    try:
        first = await engine.poll_shared(ctx)
        assert len(first.messages) == 3 and first.acquisition_metadata["route"] == "direct"
        engine.curl.request.return_value.status_code = 304
        REQUESTS.get().append(
            {
                "physical_request_id": "wire-304",
                "proof_basis": "TRANSPORT_SEND",
                "request_key": sha256(
                    ("GET:" + SOURCES[ctx.source.source_id][2]).encode()
                ).hexdigest(),
                "status_code": 304,
                "response_received_at": NOW.isoformat(),
            }
        )
        ctx.checkpoint = first.next_checkpoint
        second = await engine.poll_shared(ctx)
        assert not second.messages
        assert second.acquisition_metadata["validated_request_ids"] == ["wire-304"]
    finally:
        REQUESTS.reset(token)


def test_authenticated_xhtml_and_short_briefing_and_unknown_publication():
    xml = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
    <id>Briefing/one</id><title>Company signs agreement</title>
    <updated>2026-12-02T14:00:00Z</updated>
    <link rel="alternate" href="https://www.theinformation.com/briefings/agreement"/>
    <content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>
    The company signed an agreement to build a new computing facility in Arizona.
    Construction will begin next year, and the initial investment will total two billion dollars.
    </p></div></content></entry></feed>"""
    m = parse_feed("the_information_massive", xml, NOW, authenticated=True)[0]
    assert (
        m.publication_time_basis == "UNKNOWN_FIRST_SEEN"
        and m.raw_payload["feed_reported_published_at"] is None
    )
    c = native_article(m)
    assert c and 120 < len(c.text) < 800


@pytest.mark.parametrize("site", ["ft", "the_information"])
def test_subscriber_body_boundary_excludes_share_topic_and_audio_widgets(site):
    from doxagent.content_enrichment.quality import choose_candidate, inspect_html
    from scripts.ops.configure_premium_publisher_sites import BODY_PARAMETERS

    body = "The company will invest $2 billion in a new facility. " * 25
    marker = 'id="article-body"' if site == "ft" else 'class="clipperable-content"'
    url = (
        "https://www.ft.com/content/00000000-0000-0000-0000-000000000000"
        if site == "ft"
        else "https://www.theinformation.com/articles/facility"
    )
    page = (
        f'<html><body><h1>New facility</h1><article><div class="article-content">'
        f"<p>Share on facebook (opens in a new window)</p><p>Prefer listening?</p>"
        f"<div {marker}><p>{body}</p></div>"
        "<p>Follow the topics in this article</p><p>Unrelated recommendations.</p>"
        "</div></article></body></html>"
    )
    info = inspect_html(page, url, "New facility", strategy_parameters=BODY_PARAMETERS[site])
    c, outcome, _ = choose_candidate(info, "New facility")
    assert outcome == "FULL" and c and c.text == body.strip()


async def test_unchanged_snapshot_is_deduped_and_old_items_not_silently_lost():
    response = httpx.Response(
        200,
        text=read("information.xml"),
        headers={"etag": "abc"},
        request=httpx.Request("GET", SOURCES["the_information_massive"][2]),
    )
    adapter = SimpleNamespace(listing_request=AsyncMock(return_value=(response, "direct")))
    ctx = context("the_information_massive")
    first = await poll(adapter, ctx)
    assert len(first.messages) == 3
    # All items predate 30min; discovery still preserves the complete feed snapshot.
    second = await poll(adapter, context("the_information_massive", first.next_checkpoint))
    assert not second.messages
    assert adapter.listing_request.call_args.args[-1]["If-None-Match"] == "abc"
    modified = read("information.xml").replace("2026-12-02T08:46:11Z", "2026-12-02T13:59:00Z")
    adapter.listing_request.return_value = (
        httpx.Response(
            200, text=modified, request=httpx.Request("GET", SOURCES["the_information_massive"][2])
        ),
        "direct",
    )
    third = await poll(adapter, context("the_information_massive", first.next_checkpoint))
    assert len(third.messages) == 1


async def test_304_needs_a_real_baseline_and_refusal_never_advances_checkpoint():
    adapter = SimpleNamespace(
        listing_request=AsyncMock(return_value=(httpx.Response(304), "direct"))
    )
    with pytest.raises(ValueError, match="without_baseline"):
        await poll(adapter, context("financial_times_massive"))
    ok = await poll(
        adapter, context("financial_times_massive", {"digest": "x", "seen": {"one": "x"}})
    )
    assert not ok.messages
    adapter.listing_request.return_value = (
        httpx.Response(403, request=httpx.Request("GET", SOURCES["financial_times_massive"][2])),
        "direct",
    )
    with pytest.raises(httpx.HTTPStatusError):
        await poll(adapter, context("financial_times_massive"))


async def test_long_anonymous_paid_preview_cannot_be_full():
    rows = parse_feed("financial_times_massive", read("ft.xml"), NOW)
    m = rows[0]
    body = (
        '<html><head><link rel="canonical" href="'
        + m.url
        + '"><script type="application/ld+json">'
        + json.dumps(
            {
                "@type": "NewsArticle",
                "headline": m.title,
                "isAccessibleForFree": False,
                "articleBody": "This is a paid preview with important figures. " * 80,
            }
        )
        + "</script></head><body><article><h1>"
        + m.title
        + "</h1><p>"
        + "This is a paid preview with important figures. " * 80
        + "</p></article></body></html>"
    )
    http = SimpleNamespace(fetch=AsyncMock(return_value=Capture(200, m.url, body, {})))
    r = await public_body(
        http, MediaEnrichmentRecord("r", "r", "financial_times_massive", "MU", m.title, "", m.url)
    )
    assert r.diagnostics["outcome"] == "PARTIAL" and not r.content


@pytest.mark.parametrize("sid", list(SOURCES))
async def test_one_shared_body_then_body_regex_fanout_and_article_once(tmp_path, sid):
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from doxagent.message_bus_v2.monitoring_terms import (
        MonitoringTermsService,
        TickerMonitoringTerms,
    )
    from doxagent.message_bus_v2.schema import UpdateActor, utc_now
    from tests.test_content_enrichment_hub import _setup

    repo, bus, _, _ = _setup(tmp_path)
    bus.start_ticker("INTC")
    source = definition(sid).model_copy(update={"enabled": True})
    repo.save_source(source)
    targets = []
    for ticker, term in [("MU", "Micron"), ("INTC", "Intel")]:
        terms = TickerMonitoringTerms(
            ticker=ticker,
            expected_revision=0,
            l1_concepts=[{"concept_id": "company", "expressions": {"en": term}}],
            l2={"en": {"groups": [{"id": "company", "any": [{"literal": term}]}]}},
            massive_l2={"en": {"groups": [{"id": "company", "any": [{"literal": term}]}]}},
            definition={"relevant": term, "irrelevant": "Other"},
        )
        revision = MonitoringTermsService(repo).apply(terms, actor="test")
        binding = bus.configure_binding(ticker=ticker, source_id=sid, actor=UpdateActor.SYSTEM)
        targets.append((binding.binding_id, ticker, revision))
    m = parse_feed(
        sid, read("ft.xml" if sid == "financial_times_massive" else "information.xml"), NOW
    )[0].model_copy(
        update={
            "title": "Semiconductor capacity expands",
            "summary": None,
            "published_at": utc_now(),
        }
    )
    calls = []

    class Extractor:
        async def extract(self, record):
            calls.append(record.url)
            return MediaExtractionResult(
                record=record,
                content="Micron announced a new manufacturing agreement. " * 40,
                diagnostics={"outcome": "FULL"},
            )

        async def close(self):
            pass

    bus.live_queue = LiveQueue(bus)
    live = bus.live_queue.repository
    hub = ContentEnrichmentHub(repo, bus, extractor=Extractor())
    try:
        batch = live.prepare_input(
            source, targets, [m], observed_at=utc_now().isoformat(), unit="WIRE:all"
        )
        live.accept(batch)
        await hub.run_once()
        worker = LiveDeliveryWorker(bus)

        async def forbidden(*a, **kw):
            raise AssertionError("Massive Decision Model was invoked")

        worker.classify = forbidden
        await worker.run_available()
        assert len(calls) == 1
        with repo._connect() as d:
            assert (
                d.execute("SELECT count(*) FROM standard_messages WHERE ticker='MU'").fetchone()[0]
                == 1
            )
            assert (
                d.execute("SELECT count(*) FROM standard_messages WHERE ticker='INTC'").fetchone()[
                    0
                ]
                == 0
            )
        live.accept(batch)
        await hub.run_once()
        await worker.run_available()
        assert len(calls) == 1
    finally:
        await hub.close()


async def test_premium_body_uses_one_public_request_then_one_managed_path():
    import asyncio

    from doxagent.content_enrichment.extractor import SharedContentExtractor

    m = parse_feed("financial_times_massive", read("ft.xml"), NOW)[0]
    record = MediaEnrichmentRecord("r", "r", "financial_times_massive", "MU", m.title, "", m.url)
    engine = object.__new__(SharedContentExtractor)
    engine.start = AsyncMock()
    engine._session = object()
    engine._semaphore = asyncio.Semaphore(2)
    engine._premium_http = SimpleNamespace(
        fetch=AsyncMock(return_value=Capture(403, m.url, "", {}))
    )
    result = MediaExtractionResult(
        record=record, content="Verified subscription text.", diagnostics={"outcome": "FULL"}
    )
    engine._managed_pipeline = SimpleNamespace(extract=AsyncMock(return_value=result))
    engine._pipeline_enabled = True
    engine._disabled_hosts = set()
    out = await engine.extract_version(record, "body_v2.2")
    assert out.diagnostics["public_http_status"] == 403
    assert engine._premium_http.fetch.await_count == 1
    assert engine._managed_pipeline.extract.await_count == 1



def test_ft_campaign_landing_is_audited_without_poisoning_articles():
    xml=read("ft.xml").replace("</channel>","<item><title>FT Financial Literacy and Inclusion Campaign</title><link>https://www.ft.com/ft-seasonal-appeal?syn-track=1</link></item></channel>")
    diagnostics={}
    rows=parse_feed("financial_times_massive",xml,NOW,diagnostics=diagnostics)
    assert len(rows)==3
    assert diagnostics['non_article_entries']==[{'url':'https://www.ft.com/ft-seasonal-appeal','kind':'campaign_landing'}]


async def test_ft_unfamiliar_entry_keeps_valid_articles_and_explicit_failure_without_conditional_freeze():
    xml=read("ft.xml").replace("</channel>","<item><title>Unknown shape</title><link>https://www.ft.com/new-article-shape</link></item></channel>")
    response=httpx.Response(200,text=xml,headers={'etag':'v1'},request=httpx.Request('GET',SOURCES['financial_times_massive'][2]))
    adapter=SimpleNamespace(listing_request=AsyncMock(return_value=(response,'direct')))
    result=await poll(adapter,context('financial_times_massive'))
    assert len(result.messages)==3 and len(result.failures)==1 and not result.window_done
    assert result.failures[0].error_code=='PUBLISHER_FEED_ENTRY_INVALID'
    assert result.next_checkpoint['etag'] is None
    assert result.acquisition_metadata['invalid_entries'][0]['reason']=='ft_article_identity_invalid'
