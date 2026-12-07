import importlib.util
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.biopharma_sources import SOURCES as BIO
from doxagent.message_bus_v2.hims_sources import SOURCES, subscription_ids
from doxagent.message_bus_v2.public_listing import RECIPES, parse_listing

NOW = datetime(2026, 12, 8, tzinfo=UTC)
FIX = Path(__file__).parent / "fixtures/hims"


@pytest.mark.parametrize(
    "sid,index,file,count",
    [
        ("fda_release", 4, "fda-risk", 2),
        ("fda_release", 5, "fda-press", 3),
        ("fda_release", 6, "fda-policy", 5),
        ("ftc_press_releases", 0, "ftc", 3),
        ("hunterbrook_hims", 0, "hunter", 3),
        ("hims_related_press_releases", 0, "novo", 2),
    ],
)
def test_actual_scoped_contracts(sid, index, file, count):
    rows = parse_listing(
        RECIPES[sid][index],
        SOURCES.get(sid) or BIO[sid],
        (FIX / (file + ".html")).read_text(encoding="utf8"),
        NOW,
    )
    assert len(rows) == count
    assert len({x.url for x in rows}) == count
    assert all(x.title and x.publication_time_basis in {"DATE", "EXACT"} for x in rows)
    if file == "novo":
        assert "Novo’s Ozempic" in rows[0].title and rows[0].published_at.year == 2026
    if file == "hunter":
        assert not any("/team/" in x.url for x in rows)
    if file == "ftc":
        assert all(x.publication_time_basis == "DATE" for x in rows)


def test_new_source_collection_and_existing_ids_preserved():
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    from doxagent.message_bus_v2.manifests import initial_sources

    definitions = initial_sources()
    ids = subscription_ids(definitions, "HIMS")
    assert {
        "corporate_ir_press_releases",
        "ftc_press_releases",
        "hunterbrook_hims",
        "hims_related_press_releases",
        "fda_release",
        "stat_biotech_trials",
        "fiercebiotech_biotech",
        "endpoints_biopharma",
        "reuters_site_search",
        "yahoo_finance_news",
        "barrons_ticker_news",
        "investing_ticker_news",
    } <= ids
    assert len(RECIPES["hims_related_press_releases"]) == 3
    assert len(RECIPES["fda_release"]) == 9 and len(RECIPES["stat_biotech_trials"]) == 4
    assert len(RECIPES["fiercebiotech_biotech"]) == 4
    assert {s.endpoint_id for s in initial_endpoints() if s.owner_ticker == "HIMS"} == {
        "hims.press",
        "hims.newsroom",
    }
    assert all(
        s.target_interval_seconds == 20 for s in initial_endpoints() if s.owner_ticker == "HIMS"
    )
    assert all(
        s.default_polling_config.target_interval_seconds == 20
        for s in definitions
        if s.source_id in SOURCES
    )


def test_prepare_is_idempotent_preserves_other_tickers_and_does_not_activate(tmp_path):
    from doxagent.message_bus_v2.manifests import initial_sources
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.service import MessageBusV2Service

    repo = MessageBusV2Repository(tmp_path / "bus.db")
    bus = MessageBusV2Service(repo)
    module = importlib.util.spec_from_file_location(
        "hims_config", Path(__file__).parents[1] / "scripts/ops/configure_hims_sources.py"
    )
    cfg = importlib.util.module_from_spec(module)
    module.loader.exec_module(cfg)
    try:
        for s in initial_sources():
            bus.register_source(s)
        b = bus.configure_binding(ticker="XENE", source_id="fda_release", actor=UpdateActor.SYSTEM)
        first = cfg.configure(bus)
        before = [x.model_dump(mode="json") for x in repo.list_bindings(ticker="HIMS")]
        assert cfg.configure(bus) == first
        assert before == [x.model_dump(mode="json") for x in repo.list_bindings(ticker="HIMS")]
        assert repo.get_binding(b.binding_id) == b
        assert repo.get_ticker_state("HIMS") is None
        assert not repo.get_binding("HIMS:ftc_press_releases").enabled
        assert repo.get_binding("HIMS:corporate_ir_press_releases").source_parameters[
            "endpoint_ids"
        ] == ["hims.press", "hims.newsroom"]
    finally:
        repo.close()


def test_hunter_body_preserves_full_sections_and_research_disclosure_excludes_promotions():
    from doxagent.content_enrichment.quality import choose_candidate
    from doxagent.message_bus_v2.hims_body import inspect_hunter

    title = "An investigation into material company disclosures"
    raw = (
        "<h1>"
        + title
        + '</h1><div class="article_rich-text"><p>'
        + ("Public contracts show material economic terms and conflicts. " * 30)
        + '</p></div><div class="article_rich-text"><p>Full investigation conclusion.</p></div>'
        '<div class="article_foot-note-rich-text"><p>Source footnote: SEC filing.</p></div>'
        '<div class="rich-text-article-disclosure">Hunterbrook Capital position disclosure.</div>'
        '<div class="contributor_rich-text">BIOGRAPHY SHOULD NOT LEAK</div>'
        "<footer>SUBSCRIBE NOW</footer>"
    )
    candidate, outcome, _ = choose_candidate(
        inspect_hunter(raw, "https://hntrbrk.com/investigations/test", title), title
    )
    assert outcome == "FULL"
    assert (
        "Full investigation conclusion" in candidate.text
        and "position disclosure" in candidate.text
    )
    assert (
        "SEC filing" in candidate.text
        and "BIOGRAPHY" not in candidate.text
        and "SUBSCRIBE" not in candidate.text
    )


@pytest.mark.asyncio
async def test_fda_guidance_missing_attachment_is_not_complete_notice():
    from doxagent.message_bus_v2.hims_body import fda_guidance
    from doxagent.message_bus_v2.technology_sources import Capture
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    raw = (
        "<main><h1>Official FDA guidance</h1>"
        "<p>Download the full document to read requirements.</p></main>"
    )
    http = SimpleNamespace(
        fetch=AsyncMock(return_value=Capture(200, "https://www.fda.gov/guidance", raw, {}))
    )
    record = MediaEnrichmentRecord(
        "r", "m", "fda_release", "HIMS", "Official FDA guidance", "", "https://www.fda.gov/guidance"
    )
    r = await fda_guidance(http, BIO["fda_release"], SimpleNamespace(), record)
    assert r.diagnostics["outcome"] == "PARTIAL" and not r.content


def test_government_verified_origin_reads_and_no_unverified_nonce():
    assert RECIPES["fda_release"][5].method == "GET" and RECIPES["fda_release"][6].method == "GET"
    assert not RECIPES["fda_release"][4].fresh_query
    assert not RECIPES["fda_release"][5].fresh_query
    assert not RECIPES["fda_release"][6].fresh_query
    assert RECIPES["ftc_press_releases"][0].method == "POST"


def test_novo_missing_archive_year_does_not_guess_current_year():
    raw = (FIX / "novo.html").read_text(encoding="utf8").replace("2026", "Archive")
    rows = parse_listing(
        RECIPES["hims_related_press_releases"][0], SOURCES["hims_related_press_releases"], raw, NOW
    )
    assert all(x.publication_time_basis == "UNKNOWN_FIRST_SEEN" for x in rows)


@pytest.mark.asyncio
async def test_public_quartz_configuration_cache_is_host_scoped():
    from dataclasses import replace

    from doxagent.message_bus_v2.biopharma_http import fierce_headers
    from doxagent.message_bus_v2.technology_sources import Capture

    calls = []

    async def fetch(url, spec):
        calls.append(url)
        return Capture(200, url, 'headers["Quartz-Request-Key"]="' + spec.domain + '"', {})

    owner = SimpleNamespace()
    bio = BIO["fiercebiotech_biotech"]
    hc = replace(bio, domain="fiercehealthcare.com")
    for spec in [bio, hc, bio, hc]:
        assert (await fierce_headers(owner, fetch, spec, NOW))["Quartz-Request-Key"] == spec.domain
    assert len(calls) == 2


def test_newsroom_modal_heading_is_not_the_article_title():
    from doxagent.content_enrichment.quality import choose_candidate
    from doxagent.message_bus_v2.hims_body import inspect_newsroom

    title = "Official Hims treatment update"
    raw = (
        '<h1>Share this article</h1><h1 class="newsroom-hero-headline">'
        + title
        + '</h1><div class="post-rich-text"><p>'
        + ("The official notice contains full prescribing and commercial facts. " * 25)
        + "</p></div>"
    )
    c, out, _ = choose_candidate(
        inspect_newsroom(raw, "https://news.hims.com/newsroom/test", title), title
    )
    assert out == "FULL" and c.headline == title
