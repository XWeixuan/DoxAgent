import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.aviation_sources import SOURCES as AVIATION
from doxagent.message_bus_v2.aviation_sources import select_recipes
from doxagent.message_bus_v2.fly_sources import SOURCES, subscription_ids
from doxagent.message_bus_v2.public_listing import RECIPES, parse_listing

FIX = Path(__file__).parent / "fixtures/fly"
NOW = datetime(2026, 12, 8, tzinfo=UTC)


@pytest.mark.asyncio
async def test_northrop_warm_post_has_its_own_validated_receipt():
    from contextlib import asynccontextmanager
    from doxagent.message_bus_v2.public_listing import ListingAdapter
    from doxagent.message_bus_v2.technology_sources import TechnologyHttp
    from doxagent.message_bus_v2.poll_trace import REQUESTS,request_started
    from doxagent.message_bus_v2.schema import SourceDefinition,SharedPollContext

    @asynccontextmanager
    async def permit():yield

    async def request(key,method,url,**kwargs):
        if url.endswith('.js'):
            raw='let q="136346287",u="public-search-only-test-0123456789";'
        elif method=='POST':raw=(FIX/'northrop.json').read_text(encoding='utf8')
        else:raw='<script src="/_next/static/chunks/9-abc.js"></script>'
        kwargs['content_callback'](raw.encode())
        return SimpleNamespace(status_code=200,headers={},bus_request_event=request_started(method,url,admitted=True))

    http=TechnologyHttp();http.clients.request=AsyncMock(side_effect=request)
    adapter=ListingAdapter(None,http);recipe=RECIPES['fly_commercial_newsrooms'][0]
    source=SourceDefinition(source_id='fly_commercial_newsrooms',display_name='test',kind='api',
        adapter_ref='builtin:newswire_rss',scheduler_group='test')
    ctx=SharedPollContext(run_id='fixture',source=source,acquisition_unit='test',
        requested_at=NOW,request_permit=permit)
    try:
        for expected in [3,1]:
            events=[];token=REQUESTS.set(events)
            try:
                result=await adapter._primary(ctx,recipe,shared=True,fallback=False)
                assert not result.failures
                assert len(result.acquisition_metadata['validated_request_ids'])==expected
                assert all(event.get('list_validated')for event in events)
                ctx.checkpoint=result.next_checkpoint
            finally:REQUESTS.reset(token)
    finally:await http.close()


@pytest.mark.parametrize(
    "sid,index,file",
    [
        ("nasa_2026_releases", 0, "nasa.json"),
        ("nasa_2026_releases", 1, "clps.json"),
        ("nasa_2026_releases", 2, "moon.html"),
        ("ssc_newsroom", 0, "ssc-news.html"),
        ("ssc_newsroom", 1, "ssc-media.html"),
        ("faa_press_releases", 1, "faa.html"),
        ("nasaspaceflight_news", 0, "nsf.html"),
        ("ars_space", 0, "ars.html"),
        ("fly_commercial_newsrooms", 0, "northrop.json"),
        ("fly_commercial_newsrooms", 1, "lockheed.html"),
    ],
)
def test_real_list_contracts(sid, index, file):
    rows = parse_listing(
        RECIPES[sid][index],
        SOURCES.get(sid) or AVIATION[sid],
        (FIX / file).read_text(encoding="utf8"),
        NOW,
    )
    assert len(rows) == (3 if file == "ssc-media.html" else 2)
    assert len({r.url for r in rows}) == len(rows)
    assert all(r.title for r in rows)
    if file == "northrop.json":
        assert all(r.publication_time_basis == "DATE" for r in rows)
        assert rows[0].published_at.date().isoformat() == "2026-12-07"
    if file == "clps.json":
        assert all(r.publication_time_basis == "UNKNOWN_FIRST_SEEN" for r in rows)


def test_faa_statement_identity_download_reuse_and_updates():
    from doxagent.message_bus_v2.body_results import article_key
    from doxagent.message_bus_v2.deduplication import article_url, stable_fingerprint

    raw = (FIX / "faa.html").read_text(encoding="utf8")
    r = RECIPES["faa_press_releases"][1]
    first = parse_listing(r, AVIATION["faa_press_releases"], raw, NOW)
    repeated = parse_listing(r, AVIATION["faa_press_releases"], raw, NOW.replace(hour=1))
    assert [m.external_id for m in first] == [m.external_id for m in repeated]
    keys = [article_key(m, "faa_press_releases") for m in first]
    assert len(set(keys)) == 2
    assert all(article_url(m.url, "generic") is None for m in first)
    changed = parse_listing(
        r,
        AVIATION["faa_press_releases"],
        raw.replace("mishap investigation.", "mishap investigation. New material facts disclosed."),
        NOW,
    )
    assert changed[0].external_id == first[0].external_id
    assert stable_fingerprint(changed[0]) != stable_fingerprint(first[0])
    assert "Nov. 13" not in first[0].raw_payload["native_html"]


def test_source_grouping_scope_and_cadence():
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    from doxagent.message_bus_v2.manifests import initial_sources

    definitions = initial_sources()
    assert len({s.source_id for s in definitions}) == len(definitions)
    assert len(RECIPES["fly_commercial_newsrooms"]) == 2
    assert len(RECIPES["nasa_2026_releases"]) == 3
    assert len(RECIPES["ssc_newsroom"]) == 2
    assert all(
        s.default_polling_config.target_interval_seconds == 20
        for s in definitions
        if s.source_id in SOURCES
    )
    selected = select_recipes(
        "aviationweek_rocketlab", RECIPES["aviationweek_rocketlab"], SimpleNamespace(ticker="FLY")
    )
    assert len(selected) == 1 and selected[0].feed.endswith("/firefly-aerospace")
    assert "nasaspaceflight_news" in subscription_ids(definitions, "FLY")
    assert subscription_ids(definitions, "RKLB") == {"nasaspaceflight_news", "ars_space"}
    assert (
        next(s for s in initial_endpoints() if s.endpoint_id == "fly.press").target_interval_seconds
        == 20
    )


def test_asts_ir_reuse_is_explicit_and_unrelated_ownership_is_preserved():
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_source
    from doxagent.message_bus_v2.corporate_ir.schema import endpoints

    source = initial_source()
    binding = SimpleNamespace(
        ticker="FLY",
        source_parameters={"endpoint_ids": ["fly.press", "asts.press", "asts.custom"]},
        polling=SimpleNamespace(target_interval_seconds=20),
    )
    assert len(endpoints(source, binding)) == 3
    binding.ticker = "RKLB"
    with pytest.raises(ValueError, match="does not belong"):
        endpoints(source, binding)


def test_configuration_idempotence_terms_lifecycle_and_other_bindings(tmp_path):
    from doxagent.message_bus_v2.manifests import initial_sources
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.service import MessageBusV2Service

    module = importlib.util.spec_from_file_location(
        "fly_config", Path(__file__).parents[1] / "scripts/ops/configure_fly_sources.py"
    )
    cfg = importlib.util.module_from_spec(module)
    module.loader.exec_module(cfg)
    repo = MessageBusV2Repository(tmp_path / "bus.db")
    try:
        bus = MessageBusV2Service(repo)
        for s in initial_sources():
            bus.register_source(s)
        other = bus.configure_binding(
            ticker="RKLB", source_id="dod_contracts", actor=UpdateActor.SYSTEM
        )
        result = cfg.configure(bus)
        snapshot = [b.model_dump(mode="json") for b in repo.list_bindings()]
        assert cfg.configure(bus) == result
        assert snapshot == [b.model_dump(mode="json") for b in repo.list_bindings()]
        assert repo.get_binding(other.binding_id) == other
        assert repo.get_ticker_state("FLY") is None
        assert not repo.get_binding("FLY:nasaspaceflight_news").enabled
        assert repo.get_binding("FLY:corporate_ir_press_releases").source_parameters[
            "endpoint_ids"
        ] == ["fly.press", "asts.press", "asts.custom"]
    finally:
        repo.close()


def test_cookie_read_more_is_not_article_expansion():
    from doxagent.content_enrichment.quality import choose_candidate
    from doxagent.message_bus_v2.fly_body import inspect_nsf

    title = "Blue Origin fires up first New Glenn GS2 on historic B-2 stand"
    info = inspect_nsf(
        (FIX / "nsf-body.html").read_text(encoding="utf8"),
        "https://www.nasaspaceflight.com/2026/12/blue-origin-new-glenn-gs2-historic-b-2-stand/",
        title,
    )
    candidate, outcome, _ = choose_candidate(info, title)
    assert outcome == "FULL" and len(candidate.text) > 5000


def test_northrop_complete_short_notice_and_exact_publication_are_preserved():
    from doxagent.content_enrichment.quality import choose_candidate
    from doxagent.message_bus_v2.fly_body import inspect_northrop

    raw = (FIX / "northrop-body.html").read_text(encoding="utf8")
    title = "Northrop Grumman Marks 75 Years on the New York Stock Exchange, To Ring Closing Bell"
    info = inspect_northrop(
        raw, "https://news.northropgrumman.com/investor-relations/notice", title
    )
    candidate, outcome, _ = choose_candidate(info, title)
    assert outcome == "SHORT_FULL" and 500 < len(candidate.text) < 800
    assert info.publisher_published_at == "2026-12-07T15:00:00+00:00"
    assert candidate.text.count("Northrop Grumman is a leading global") == 1
    assert inspect_northrop(
        raw, "https://news.northropgrumman.com/wrong", "Different news"
    ).access_reason


@pytest.mark.asyncio
async def test_anonymous_paid_aviation_preview_never_qualifies_as_full():
    from doxagent.message_bus_v2.defense_body import DefenseBodyReader
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    title = "Paid launch market analysis"
    url = "https://aviationweek.com/space/launch-vehicles-propulsion/test"
    raw = (
        "<h1>"
        + title
        + '</h1><script type="application/ld+json">'
        + json.dumps({"@type": "NewsArticle", "headline": title, "isAccessibleForFree": False})
        + "</script><article><p>"
        + ("This preview contains substantial financial and operational information. " * 30)
        + "</p></article>"
    )
    http = SimpleNamespace(
        fetch=AsyncMock(
            return_value=SimpleNamespace(
                status=200, text=raw, url=url, headers={}, transport_retries=0
            )
        )
    )
    record = MediaEnrichmentRecord("r", "m", "aviationweek_rocketlab", "FLY", title, "", url)
    result = await DefenseBodyReader(http).extract(
        SimpleNamespace(
            source=SimpleNamespace(source_id="aviationweek_rocketlab"),
            message=SimpleNamespace(title=title, raw_payload={}, metadata={}),
        ),
        record,
    )
    assert result.diagnostics["outcome"] == "UNAVAILABLE"
    assert result.reason == "subscription_required" and not result.content


@pytest.mark.asyncio
async def test_northrop_frontend_key_bootstrap_and_search_filters_are_reused():
    from doxagent.message_bus_v2.fly_http import fetch_listing
    from doxagent.message_bus_v2.technology_sources import Capture

    script = 'let q="136346287",u="public-search-only-test-0123456789";'
    mock = AsyncMock(
        side_effect=[
            Capture(200, "", '<script src="/_next/static/chunks/9-abc.js"></script>', {}),
            Capture(200, "", script, {}),
            Capture(200, "", "{}", {}),
            Capture(200, "", "{}", {}),
        ]
    )
    adapter = SimpleNamespace(http=SimpleNamespace(), _fetch=mock)
    recipe = RECIPES["fly_commercial_newsrooms"][0]
    spec = SOURCES["fly_commercial_newsrooms"]
    await fetch_listing(adapter, recipe, spec, {}, None)
    await fetch_listing(adapter, recipe, spec, {}, None)
    assert mock.await_count == 4
    call = mock.await_args
    assert call.args[0].endswith("/136346287")
    search = call.kwargs["json_body"]["widget"]["items"][0]["search"]
    assert search["filter"]["filters"] == [
        {"name": "section", "type": "eq", "value": "news"},
        {"name": "is_english", "type": "eq", "value": "true"},
    ]
