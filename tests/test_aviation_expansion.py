import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.aviation_sources import AW_ENTRIES, CATALOG, SOURCES, subscription_ids
from doxagent.message_bus_v2.public_listing import RECIPES, endpoint_units, parse_listing
from doxagent.message_bus_v2.technology_sources import Capture

FIX = Path(__file__).parent / "fixtures/aviation"
NOW = datetime(2026, 12, 6, 14, tzinfo=UTC)


@pytest.mark.parametrize(
    "sid,index,file,count",
    [
        ("faa_press_releases", 0, "faa.html", 10),
        ("ain_futureflight", 0, "ain-native.json", 20),
        ("achr_related_newsrooms", 0, "insitu-news.json", 2),
        ("achr_related_newsrooms", 1, "wisk.html", 6),
        ("achr_related_newsrooms", 2, "skygrid-news.json", 2),
        ("achr_related_newsrooms", 3, "anduril-native.json", 2),
        ("achr_related_newsrooms", 4, "stellantis.html", 3),
        ("evtol_insights_news", 0, "evtol-news.json", 2),
        ("war_zone_air", 0, "twz-news.json", 2),
        ("aviationweek_rocketlab", 0, "aviation-rklb.html", 25),
        ("aviationweek_rocketlab", 1, "aviation-achr.html", 25),
        ("breakingdefense_space", 1, "breaking-air.html", 12),
    ],
)
def test_real_listing_contracts(sid, index, file, count):
    rows = parse_listing(
        RECIPES[sid][index], SOURCES[sid], (FIX / file).read_text(encoding="utf8"), NOW
    )
    assert len(rows) == count
    assert len({m.url for m in rows}) == count
    assert all(SOURCES[sid].accepts(m.url) for m in rows)


def test_aviation_week_topics_are_isolated_at_actual_unit_selection():
    from doxagent.message_bus_v2.defense_sources import initial_sources

    s = next(s for s in initial_sources() if s.source_id == "aviationweek_rocketlab")
    for ticker, url in AW_ENTRIES.items():
        units = endpoint_units(s, SimpleNamespace(ticker=ticker))
        assert len(units) == 1
        assert [r.feed for r in units.values()] == [url]
    with pytest.raises(ValueError, match="not_configured"):
        endpoint_units(s, SimpleNamespace(ticker="SNOW"))


@pytest.mark.asyncio
async def test_historical_sweep_retains_achr_topic_isolation():
    from unittest.mock import AsyncMock

    from doxagent.message_bus_v2.defense_sources import initial_sources
    from doxagent.message_bus_v2.public_listing import ListingAdapter
    from doxagent.message_bus_v2.schema import PollResult

    source = next(s for s in initial_sources() if s.source_id == "aviationweek_rocketlab")
    adapter = ListingAdapter(SimpleNamespace(), SimpleNamespace())
    adapter._one = AsyncMock(return_value=PollResult(window_done=True))
    context = SimpleNamespace(
        source=source,
        binding=SimpleNamespace(ticker="ACHR"),
        acquisition_unit="TAIL:SWEEP",
        window_cutoff=NOW,
    )
    await adapter._poll(context, shared=False)
    assert adapter._one.await_count == 1
    assert adapter._one.call_args.args[1].feed == AW_ENTRIES["ACHR"]


@pytest.mark.asyncio
async def test_anduril_uses_real_frontend_query_and_caches_public_bootstrap():
    from doxagent.message_bus_v2.aviation_http import fetch_listing

    recipe = RECIPES["achr_related_newsrooms"][3]
    calls = []

    async def fetch(url, spec, **kwargs):
        calls.append((url, kwargs))
        if url == recipe.url:
            body = '<script src="assets/js/app.test.js"></script>'
        elif "/assets/js/" in url:
            body = 'client.searchClient("TESTAPP01","abcdef1234567890")'
        else:
            assert kwargs["json_body"]["filters"] == '_type:article AND NOT categories:"voyager"'
            assert kwargs["method"] == "POST"
            body = (FIX / "anduril-native.json").read_text(encoding="utf8")
        return Capture(200, url, body, {})

    adapter = SimpleNamespace(http=SimpleNamespace(), _fetch=fetch)
    await fetch_listing(adapter, recipe, SOURCES["achr_related_newsrooms"], {}, None)
    await fetch_listing(adapter, recipe, SOURCES["achr_related_newsrooms"], {}, None)
    assert len(calls) == 4
    assert calls[-1][0] == "https://testapp01-dsn.algolia.net/1/indexes/content/query"


@pytest.mark.asyncio
async def test_futureflight_uses_same_native_subject_filter_as_frontend():
    from unittest.mock import AsyncMock

    from doxagent.message_bus_v2.aviation_http import fetch_listing

    adapter = SimpleNamespace(_fetch=AsyncMock(return_value=Capture(200, "url", "{}", {})))
    recipe = RECIPES["ain_futureflight"][0]
    await fetch_listing(adapter, recipe, SOURCES["ain_futureflight"], {}, None)
    assert adapter._fetch.call_args.kwargs["json_body"] == {
        "limit": 20,
        "field_name": "field_ain_subject_area",
        "field_value": "84",
        "offset": 0,
    }


@pytest.mark.asyncio
async def test_anduril_body_is_verified_ssg_not_index_excerpt():
    from unittest.mock import AsyncMock

    from doxagent.message_bus_v2.aviation_body import anduril_body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    m = parse_listing(
        RECIPES["achr_related_newsrooms"][3],
        SOURCES["achr_related_newsrooms"],
        (FIX / "anduril-native.json").read_text(encoding="utf8"),
        NOW,
    )[0]
    rec = MediaEnrichmentRecord(
        "read", "read", "achr_related_newsrooms", "ACHR", m.title, "", m.url
    )
    http = SimpleNamespace(
        fetch=AsyncMock(
            return_value=Capture(
                200, m.url, (FIX / "anduril-body.html").read_text(encoding="utf8"), {}
            )
        )
    )
    r = await anduril_body(http, SOURCES["achr_related_newsrooms"], SimpleNamespace(message=m), rec)
    assert r.diagnostics["outcome"] == "FULL" and len(r.content) > 3000
    assert r.diagnostics["publisher_published_at"] is None
    m.raw_payload["publisher_article_id"] = "wrong"
    with pytest.raises(ValueError, match="identity_mismatch"):
        await anduril_body(http, SOURCES["achr_related_newsrooms"], SimpleNamespace(message=m), rec)


def test_short_stellantis_release_keeps_real_webcast_details_not_boilerplate():
    from lxml import html

    from doxagent.content_enrichment.quality import choose_candidate
    from doxagent.message_bus_v2.aviation_body import inspect_stellantis

    raw = (FIX / "stellantis-body.html").read_text(encoding="utf8")
    d = html.fromstring(raw)
    url = d.xpath('//link[@rel="canonical"]/@href')[0]
    title = d.xpath("string(//h1)")
    candidate, outcome, _ = choose_candidate(inspect_stellantis(raw, url, title), title)
    assert outcome == "SHORT_FULL"
    assert "2:00 p.m. CET / 8:00 a.m. EST" in candidate.text
    assert "maserati-day-2026" in candidate.text
    assert "About Stellantis" not in candidate.text


def test_complete_short_article_flag_does_not_accept_previews_or_expansion():
    from doxagent.content_enrichment.quality import Candidate, Inspection, choose_candidate

    body = "Official media advisory with full event details. " * 4 + "https://example.com/event"
    info = Inspection(
        page_kind="article",
        headline="Title",
        candidates=[Candidate(body, "publisher_dom", True, "Title", complete=False)],
    )
    assert choose_candidate(info, "Title")[0] is None
    info.candidates = [Candidate(body, "publisher_dom", True, "Title", complete=True)]
    assert choose_candidate(info, "Title")[1] == "SHORT_FULL"
    info.expansion_required = True
    assert choose_candidate(info, "Title")[0] is None
    info.expansion_required = False
    info.candidates = [Candidate(body + "...", "publisher_dom", True, "Title", complete=True)]
    assert choose_candidate(info, "Title")[0] is None


def test_archer_does_not_guess_clock_and_preserves_publisher_revision():
    from doxagent.message_bus_v2.corporate_ir.body import exact_publication
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir

    specs = initial_endpoints()
    assert len({s.endpoint_id for s in specs}) == len(specs)
    spec = next(s for s in specs if s.endpoint_id == "achr.press")
    raw = (FIX.parent / "corporate_ir/achr.press.txt").read_text(encoding="utf8")
    rows, _ = parse_ir(spec, raw)
    assert len(rows) == 2 and all(m.publication_time_basis == "DATE" for m in rows)
    assert rows[0].raw_payload["provider_version"]
    assert spec.target_interval_seconds == 5
    assert (
        exact_publication(
            '<script type="application/ld+json">'
            '{"@type":"NewsArticle","datePublished":"2026-12-02T07:00:00Z"}</script>',
            spec,
        )
        is None
    )


@pytest.mark.asyncio
async def test_wisk_midnight_jsonld_does_not_upgrade_civil_date_precision():
    from unittest.mock import AsyncMock

    from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    m = parse_listing(
        RECIPES["achr_related_newsrooms"][1],
        SOURCES["achr_related_newsrooms"],
        (FIX / "wisk.html").read_text(encoding="utf8"),
        NOW,
    )[0]
    raw = (
        '<html><head><link rel="canonical" href="' + m.url + '">'
        '<script type="application/ld+json">'
        '{"@type":"NewsArticle","datePublished":"2026-12-02T00:00:00Z"}'
        "</script></head><body><article><h1>"
        + m.title
        + "</h1><p>"
        + "The official release contains complete acquisition details. " * 50
        + "</p></article></body></html>"
    )
    http = SimpleNamespace(fetch=AsyncMock(return_value=Capture(200, m.url, raw, {})))
    reader = TechnologyBodyReader(http)
    rec = MediaEnrichmentRecord(
        "read", "read", "achr_related_newsrooms", "ACHR", m.title, "", m.url
    )
    result = await reader.extract(
        SimpleNamespace(
            source=SimpleNamespace(
                source_id="achr_related_newsrooms", adapter_ref="builtin:technology_public@1"
            ),
            message=m,
        ),
        rec,
    )
    assert result.succeeded
    assert result.diagnostics["publisher_published_at"] is None


def test_achr_portfolio_includes_all_globals_and_only_requested_industry():
    from doxagent.message_bus_v2.manifests import initial_sources

    ids = subscription_ids(initial_sources(), "ACHR")
    assert {
        "reuters_site_search",
        "investing_ticker_news",
        "investorshub_ticker_news",
        "barrons_ticker_news",
        "yahoo_finance_news",
        "corporate_ir_press_releases",
    } <= ids
    assert {s.source_id for s in CATALOG} <= ids
    assert {
        "dod_contracts",
        "dod_releases",
        "defensescoop_drones",
        "shephard_uncrewed",
        "army_news_releases",
        "darpa_news",
        "breakingdefense_space",
        "aviationweek_rocketlab",
    } <= ids
    assert "iridium_press_releases" not in ids and "aviationweek_rss" not in ids


def test_configuration_is_idempotent_preserves_rklb_and_does_not_start_ticker(tmp_path):
    from doxagent.message_bus_v2.manifests import initial_sources
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.service import MessageBusV2Service

    p = Path(__file__).parents[1] / "scripts/ops/configure_achr_sources.py"
    spec = importlib.util.spec_from_file_location("achr_config", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo = MessageBusV2Repository(tmp_path / "bus.db")
    bus = MessageBusV2Service(repo)
    try:
        for source in initial_sources():
            bus.register_source(source)
        original = bus.configure_binding(
            ticker="RKLB", source_id="aviationweek_rocketlab", actor=UpdateActor.SYSTEM
        )
        first = mod.configure(bus)
        values = [b.model_dump(mode="json") for b in repo.list_bindings(ticker="ACHR")]
        assert mod.configure(bus) == first
        assert values == [b.model_dump(mode="json") for b in repo.list_bindings(ticker="ACHR")]
        assert repo.get_binding(original.binding_id) == original
        assert repo.get_ticker_state("ACHR") is None
        assert not repo.get_binding("ACHR:faa_press_releases").enabled
        assert repo.get_binding("ACHR:corporate_ir_press_releases").source_parameters == {
            "endpoint_ids": ["achr.press"]
        }
    finally:
        repo.close()
