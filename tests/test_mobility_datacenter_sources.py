import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.mobility_datacenter_parsers import parse_listing
from doxagent.message_bus_v2.mobility_datacenter_sources import (
    SOURCES,
    initial_sources,
    listing_recipes,
    subscription_ids,
)
from doxagent.message_bus_v2.technology_sources import Capture

FIXTURES = Path(__file__).parent / "fixtures" / "mobility_datacenter"
NOW = datetime(2026, 12, 9, tzinfo=UTC)
CASES = [
    ("federal_register_transport", 0, "fr-search-4.json"),
    ("trucking_dive", 0, "trucking-urllib-2.html"),
    ("transport_topics_autonomous", 0, "tt-us-3.html"),
    ("landline_news", 0, "landline.html"),
    ("teamsters_driverless", 0, "teamsters.html"),
    ("aur_partner_news", 0, "volvo-api-5.json"),
    ("aur_partner_news", 1, "aumovio.html"),
    ("aur_partner_news", 2, "paccar-q4-2.json"),
    ("aur_state_dmv", 0, "tx-us-3.html"),
    ("aur_state_dmv", 1, "dmv-ca.html"),
    ("ferc_news", 0, "ferc-us-2.html"),
    ("bisnow_datacenter", 0, "bisnow.html"),
    ("apld_customer_news", 0, "coreweave-q4-2.json"),
    ("apld_customer_news", 1, "babcock.html"),
    ("apld_customer_news", 2, "mdu-q4-2.json"),
    ("apld_customer_news", 3, "mac-api-5.json"),
    ("apld_customer_news", 4, "oracle-q4-2.json"),
    ("apld_local_projects", 0, "wbrc-api-4.json"),
]


def parse(sid, index, raw):
    return parse_listing(listing_recipes()[sid][index], SOURCES[sid], raw, NOW)


@pytest.mark.parametrize("sid,index,file", CASES)
def test_publisher_contracts_and_challenge_rejection(sid, index, file):
    messages = parse(sid, index, (FIXTURES / file).read_text(encoding="utf8"))
    assert messages and len({m.url for m in messages}) == len(messages)
    assert all(m.title and SOURCES[sid].accepts(m.url) for m in messages)
    with pytest.raises((ValueError, KeyError, TypeError)):
        parse(sid, index, "<html><h1>Just a moment...</h1></html>")


def test_public_inspection_exact_agencies_and_public_clock_not_future_publication():
    data = json.loads((FIXTURES / "fr-search-4.json").read_text())
    other = {**data["results"][0], "agencies": [{"id": 14, "parent_id": 492}]}
    data["results"].append(other)
    messages = parse("federal_register_transport", 0, json.dumps(data))
    assert len(messages) == 2
    assert all(m.published_at.date().isoformat() == "2026-12-08" for m in messages)
    assert all(m.raw_payload["scheduled_publication_date"] == "2026-12-09" for m in messages)
    assert all(m.metadata["publisher_time_kind"] == "public_inspection_filed" for m in messages)
    assert parse("federal_register_transport", 0, '{"results":[],"count":0}') == []


def test_unsorted_aumovio_scans_last_card_and_removes_translation_duplicates():
    rows = parse("aur_partner_news", 1, (FIXTURES / "aumovio.html").read_text())
    assert "20261207-india" in rows[0].url
    assert all(not m.url.upper().endswith("-RO.HTML") for m in rows)
    assert rows[0].publication_time_basis == "EXACT"


def test_wordpress_category_enforced_and_listing_contains_no_bodies():
    row = {
        "id": 17,
        "link": "https://techcrunch.com/2026/12/08/news/",
        "title": {"rendered": "Autonomous truck launch"},
        "categories": [2401],
        "date_gmt": "2026-12-08T16:00:00",
        "modified_gmt": "2026-12-08T16:05:00",
    }
    m = parse("techcrunch_transportation", 0, json.dumps([row]))[0]
    assert m.published_at.hour == 16 and m.publication_time_basis == "EXACT"
    assert "native_html" not in m.raw_payload
    row["categories"] = [5]
    with pytest.raises(ValueError, match="category_mismatch"):
        parse("techcrunch_transportation", 0, json.dumps([row]))


def test_ir_owner_canonical_links_and_time_precision():
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir

    for s in initial_endpoints():
        if s.owner_ticker not in {"AUR", "APLD"}:
            continue
        f = (
            "aur-algolia-5.json"
            if s.endpoint_id == "aur.newsroom"
            else "aur-ir.html"
            if s.owner_ticker == "AUR"
            else "apld-ir.html"
        )
        rows, _ = parse_ir(s, (FIXTURES / f).read_text(encoding="utf8"))
        assert rows and all(
            s.accepts_ticker(s.owner_ticker) and not s.accepts_ticker("NBIS") for _ in rows
        )
        assert all(
            m.publication_time_basis == ("EXACT" if s.owner_ticker == "APLD" else "DATE")
            for m in rows
        )
        assert all("axios.com" not in m.url for m in rows)


def test_source_portfolios_and_current_shared_cadence():
    from doxagent.message_bus_v2.manifests import initial_sources as all_sources
    from doxagent.message_bus_v2.public_listing import RECIPES, endpoint_units
    from doxagent.message_bus_v2.schema import TickerSourceBinding

    ss = all_sources()
    assert len(initial_sources()) == 13
    assert "reuters_site_search" not in subscription_ids(ss, "AUR")
    assert "reuters_site_search" in subscription_ids(ss, "APLD")
    assert "apld_customer_news" not in subscription_ids(ss, "AUR")
    assert "aur_partner_news" not in subscription_ids(ss, "APLD")
    for t in ("NBIS", "BE", "CEG"):
        assert subscription_ids(ss, t) == {"ferc_news", "bisnow_datacenter"}
    for s in initial_sources():
        assert s.default_polling_config.target_interval_seconds == 20
        assert all(
            not r.fresh_query and r.rss_fallback is False and r.max_age_seconds is None
            for r in RECIPES[s.source_id]
        )
        # Every requested internal entry has its own stable FEED work unit.
        b = TickerSourceBinding(
            binding_id="APLD:" + s.source_id, ticker="APLD", source_id=s.source_id
        )
        assert len(endpoint_units(s, b)) == len(SOURCES[s.source_id].urls)


def test_configuration_is_idempotent_and_does_not_activate_tickers(tmp_path):
    from scripts.ops.configure_mobility_datacenter_sources import configure
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.db")
    states = {t: repo.get_ticker_state(t) for t in ("AUR", "APLD", "NBIS", "BE", "CEG")}
    from doxagent.message_bus_v2.schema import UpdateActor
    bus.configure_binding(ticker="AUR", source_id="reuters_site_search", actor=UpdateActor.SYSTEM)
    before_ir = bus.require_source("corporate_ir_press_releases").default_parameters["endpoints"]
    configure(bus)
    saved = [b.model_dump(mode="json") for t in states for b in repo.list_bindings(ticker=t)]
    configure(bus)
    assert saved == [
        b.model_dump(mode="json") for t in states for b in repo.list_bindings(ticker=t)
    ]
    assert states == {t: repo.get_ticker_state(t) for t in states}
    assert repo.get_binding("AUR:reuters_site_search") is None
    assert (
        repo.get_binding("AUR:reuters_site_search", include_tombstoned=True).tombstoned_at
        is not None
    )
    assert repo.get_binding("AUR:corporate_ir_press_releases").source_parameters[
        "endpoint_ids"
    ] == ["aur.press", "aur.newsroom"]
    assert repo.get_binding("APLD:corporate_ir_press_releases").source_parameters[
        "endpoint_ids"
    ] == ["apld.press"]
    after = bus.require_source("corporate_ir_press_releases").default_parameters["endpoints"]
    assert all(row in after for row in before_ir)
    assert {b.source_id for b in repo.list_bindings(ticker="NBIS")} >= {
        "ferc_news",
        "bisnow_datacenter",
    }


@pytest.mark.asyncio
async def test_public_inspection_body_validates_document_identity():
    from doxagent.message_bus_v2.mobility_datacenter_body import public_inspection_body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    m = parse("federal_register_transport", 0, (FIXTURES / "fr-search-4.json").read_text())[0]
    record = MediaEnrichmentRecord(
        "x", "x", "federal_register_transport", "AUR", m.title, "", m.url
    )
    http = SimpleNamespace(
        fetch=AsyncMock(
            return_value=Capture(200, m.url, (FIXTURES / "fr-body.txt").read_text(), {})
        )
    )
    job = SimpleNamespace(message=m)
    result = await public_inspection_body(http, SOURCES["federal_register_transport"], job, record)
    assert result.diagnostics["outcome"] == "FULL" and len(result.content) > 30000
    http.fetch.return_value = Capture(200, m.url, "<html>Just a moment...</html>", {})
    with pytest.raises(ValueError, match="content_mismatch"):
        await public_inspection_body(http, SOURCES["federal_register_transport"], job, record)
    m.raw_payload["raw_text_url"] = "https://evil.invalid/document.txt"
    with pytest.raises(ValueError, match="identity_mismatch"):
        await public_inspection_body(http, SOURCES["federal_register_transport"], job, record)


@pytest.mark.asyncio
async def test_ferc_by_ticker_physically_shares_one_feed_for_four_targets(tmp_path):
    from doxagent.message_bus_v2.schema import TickerSourceBinding
    from tests.test_message_collection_plane import setup_plane

    _, _, worker, _, _ = setup_plane(tmp_path)
    cfg = worker.config_loader()
    source = next(s for s in initial_sources() if s.source_id == "ferc_news")
    cfg.sources = {source.source_id: source}
    cfg.bindings = {
        t + ":ferc_news": TickerSourceBinding(
            binding_id=t + ":ferc_news", ticker=t, source_id=source.source_id
        )
        for t in ("APLD", "NBIS", "BE", "CEG")
    }
    cfg.seeds = {}
    await worker.refresh(seeds=True)
    jobs = [job for key, job in worker.desired.items() if key[0] == "ferc_news"]
    assert len(jobs) == 1 and len(jobs[0][1]) == 4


def test_user_abandoned_monitor_is_not_scheduled_or_a_body_host():
    spec = SOURCES["apld_local_projects"]
    assert len(spec.urls) == 1 and "wbrc.com" in spec.urls[0]
    assert len(listing_recipes()[spec.source_id]) == 1
    assert not spec.accepts("https://northdakotamonitor.com/2026/12/08/news/")
