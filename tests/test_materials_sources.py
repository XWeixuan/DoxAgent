import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.materials_sources import (
    SOURCES,
    initial_sources,
    listing_recipes,
)
from doxagent.message_bus_v2.materials_parsers import parse_listing, parse_nist
from doxagent.message_bus_v2.materials_body import smm_body, nist_body
from doxagent.message_bus_v2.energy_catalog import SOURCES as ENERGY
from doxagent.message_bus_v2.technology_sources import Capture
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
from scripts.ops.configure_materials_sources import configure
from tests.fixtures.message_bus_v2 import _bus

ROOT = Path(__file__).parent / "fixtures/materials"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def parse(sid, name, index=0):
    return parse_listing(
        listing_recipes()[sid][index], (ROOT / name).read_text(encoding="utf-8"), NOW
    )


def test_external_grouping_modes_cadence_and_approved_direct_route():
    definitions = initial_sources()
    assert len(definitions) == 9
    assert sum(len(rs) for rs in listing_recipes().values()) == 13
    assert all(s.default_polling_config.target_interval_seconds == 20 for s in definitions)
    assert all(s.distribution_policy.require_complete_body for s in definitions)
    assert SOURCES["mofcom_announcements"].route == "server-direct"
    assert all(r.route == "jp-standard-6" for r in listing_recipes()["mofcom_announcements"])
    assert SOURCES["dla_strategic_materials"].tickers == ("UAMY",)
    assert all(
        r.cache_diagnostic_only and not r.fresh_query
        for rs in listing_recipes().values()
        for r in rs
    )


@pytest.mark.parametrize(
    "sid,name",
    [
        ("mofcom_announcements", "mofcom.html"),
        ("doe_critical_minerals", "doe.html"),
        ("exim_news", "exim.html"),
        ("dla_strategic_materials", "dla.html"),
    ],
)
def test_real_scoped_html_keeps_civil_day_precision(sid, name):
    rows = parse(sid, name)
    assert rows and all(r.publication_time_basis == "DATE" for r in rows)
    assert all(SOURCES[sid].accepts(r.url) for r in rows)


def test_doe_does_not_take_global_recommendations():
    raw = (ROOT / "doe.html").read_text(encoding="utf-8")
    row = parse_listing(
        listing_recipes()["doe_critical_minerals"][0],
        raw + '<div class="views-row"><a href="/fake">Unrelated</a></div>',
        NOW,
    )
    assert all("fake" not in m.url for m in row)


def test_smm_native_metal_scope_exact_clock_and_stable_urls():
    raw = json.loads((ROOT / "smm.json").read_text(encoding="utf-8"))
    rows = parse("smm_critical_materials", "smm.json")
    assert len(rows) == 2 and all(m.publication_time_basis == "EXACT" for m in rows)
    raw["data"]["news_list"][0]["news_metal_ids"] = "324"
    with pytest.raises(ValueError, match="metal_scope"):
        parse_listing(listing_recipes()["smm_critical_materials"][0], json.dumps(raw), NOW)


def test_mining_http_and_feed_union_includes_republished_web_articles():
    http = parse("mining_critical_minerals", "mining.json")
    rss = parse("mining_critical_minerals", "mining.xml", 1)
    assert all("www.mining.com" in m.url for m in http + rss)
    assert any("/web/" in m.url for m in rss)
    assert not any("/web/" in m.url for m in http)
    assert http[0].url == rss[0].url
    assert len({m.url for m in http + rss}) == 3


def test_nist_chips_uses_date_not_template_noon_and_marks_attachment_path():
    for name, url, flag in [
        ("nist.html", ENERGY["nist_news"].urls[0], False),
        ("nist-chips.html", ENERGY["nist_news"].urls[1], True),
    ]:
        rows = parse_nist(ENERGY["nist_news"], (ROOT / name).read_text(encoding="utf-8"), url, NOW)
        assert rows and all(m.publication_time_basis == "DATE" for m in rows)
        assert all(m.raw_payload["nist_chips"] is flag for m in rows)


def test_alm_ir_all_filter_includes_newsletters_and_ownership():
    from doxagent.message_bus_v2.corporate_ir.schema import endpoints
    from doxagent.message_bus_v2.schema import TickerSourceBinding

    specs = {
        s.owner_ticker: s for s in initial_endpoints() if s.owner_ticker in {"USAR", "UAMY", "ALM"}
    }
    assert len(specs) == 3 and all(s.target_interval_seconds == 20 for s in specs.values())
    rows, _ = parse_ir(specs["ALM"], (ROOT / "alm.json").read_text(encoding="utf-8"))
    assert "gas station" in rows[0].title
    assert rows[0].publication_time_basis == "EXACT"
    with pytest.raises(ValueError, match="does not belong"):
        endpoints(
            SimpleNamespace(
                default_parameters={
                    "endpoints": [s.model_dump(mode="json") for s in specs.values()]
                }
            ),
            TickerSourceBinding(
                binding_id="ALM:corporate_ir_press_releases",
                ticker="ALM",
                source_id="corporate_ir_press_releases",
                source_parameters={"endpoint_ids": ["uamy.press"]},
            ),
        )


def test_configuration_is_idempotent_and_preserves_terms_states_and_global_scope(tmp_path):
    repo, bus = _bus(tmp_path / "bus.db")
    first = configure(bus)
    assert configure(bus) == first
    for t in ["USAR", "UAMY", "ALM"]:
        assert repo.get_ticker_state(t) is None
        assert t + ":corporate_ir_press_releases" in {
            b.binding_id for b in repo.list_bindings(ticker=t)
        }
    assert repo.get_binding("UAMY:reuters_site_search") is None
    assert repo.get_binding("USAR:reuters_site_search") is not None
    assert repo.get_binding("ALM:reuters_site_search") is not None
    assert {b.ticker for b in repo.list_bindings(source_id="dla_strategic_materials")} == {"UAMY"}
    assert {b.ticker for b in repo.list_bindings(source_id="nist_news")} == {"IONQ", "USAR"}
    assert repo.get_source("nist_news").acquisition_mode.value == "by_ticker"
    repo.close()


@pytest.mark.parametrize(
    "flash,protected,expected",
    [(True, False, "SHORT_FULL"), (False, False, "UNAVAILABLE"), (True, True, "UNAVAILABLE")],
)
async def test_only_public_native_flash_profile_is_complete_body(flash, protected, expected):
    m = parse("smm_critical_materials", "smm.json")[0]
    row = {
        "news_id": m.raw_payload["publisher_article_id"],
        "title_en": m.title,
        "is_login_visible": protected,
        "content": "",
        "news_type_ids": "94" if flash else "1",
        "profile": "The company has announced a new supply agreement. Deliveries will begin in December with the first shipment of 200 metric tons. The contract covers antimony used in defense production.",
    }
    fetch = AsyncMock(
        side_effect=[
            Capture(
                200,
                "https://platform.metal.com",
                json.dumps({"code": 100000, "data": {"news_info": row}}),
                {},
            ),
            RuntimeError("LOGIN_REQUIRED"),
        ]
    )
    result = await smm_body(
        SimpleNamespace(http=SimpleNamespace(fetch=fetch)),
        SOURCES["smm_critical_materials"],
        SimpleNamespace(message=m),
        MediaEnrichmentRecord("r", "r", "smm_critical_materials", "USAR", m.title, "", m.url),
    )
    assert result.diagnostics["outcome"] == expected
    assert fetch.await_count == (1 if expected == "SHORT_FULL" else 2)


async def test_nist_pdf_failure_cannot_become_full_and_does_not_refetch_main():
    m = parse_nist(
        ENERGY["nist_news"],
        (ROOT / "nist-chips.html").read_text(encoding="utf-8"),
        ENERGY["nist_news"].urls[1],
        NOW,
    )[0]
    raw = (
        '<section class="nist-page__content"><h1>'
        + m.title
        + '</h1><p>Click <a href="/document/diraq-chips-press-release">here</a> for PDF version of this press release.</p></section>'
    )
    fetch = AsyncMock(
        side_effect=[
            Capture(200, m.url, raw, {}),
            Capture(503, "https://www.nist.gov/document/diraq-chips-press-release", "", {}),
        ]
    )
    result = await nist_body(
        SimpleNamespace(fetch=fetch),
        ENERGY["nist_news"],
        SimpleNamespace(message=m),
        MediaEnrichmentRecord("r", "r", "nist_news", "USAR", m.title, "", m.url),
    )
    assert result.diagnostics["outcome"] == "PARTIAL"
    assert fetch.await_count == 2


def test_user_terms_apply_preserves_existing_massive_and_is_idempotent(tmp_path):
    from scripts.ops.apply_materials_monitoring_terms import apply_inputs, FILES
    from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
    from tests.test_message_bus_monitoring_terms import _terms

    repo, bus = _bus(tmp_path / "bus.db")
    service = MonitoringTermsService(repo)
    terms = _terms().model_copy(update={"ticker": "USAR", "massive_l2": {"en": _terms().l2["en"]}})
    service.apply(terms, actor="test")
    for ticker, name in FILES.items():
        value = _terms().model_copy(update={"ticker": ticker}).model_dump(mode="json")
        value["massive_l2"] = {}
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    first = apply_inputs(repo, tmp_path, apply=True)
    assert first["USAR"]["preserved_existing_massive"]
    assert service.get("USAR")[1].massive_l2 == terms.massive_l2
    assert not service.get("ALM")[1].massive_l2
    second = apply_inputs(repo, tmp_path, apply=True)
    assert {t: r["applied_revision"] for t, r in first.items()} == {
        t: r["applied_revision"] for t, r in second.items()
    }
    copied = apply_inputs(repo, tmp_path, apply=True, english_l2_as_massive=True)
    for ticker in ["USAR", "UAMY", "ALM"]:
        found = service.get(ticker)[1]
        assert found.massive_l2["en"] == found.l2["en"]
        assert copied[ticker]["english_l2_copied_to_massive"]
    repo.close()


async def test_nist_template_noon_cannot_be_promoted_by_body(monkeypatch):
    from doxagent.message_bus_v2.energy_body import EnergyBodyReader
    from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
    from doxagent.monitoring.media_enrichment import MediaExtractionResult

    m = parse_nist(
        ENERGY["nist_news"],
        (ROOT / "nist.html").read_text(encoding="utf-8"),
        ENERGY["nist_news"].urls[0],
        NOW,
    )[0]
    record = MediaEnrichmentRecord("r", "r", "nist_news", "USAR", m.title, "", m.url)
    result = MediaExtractionResult(
        record=record,
        content="Complete article",
        http_status=200,
        diagnostics={"outcome": "FULL", "publisher_published_at": "2026-11-19T12:00:00Z"},
    )
    monkeypatch.setattr(TechnologyBodyReader, "extract", AsyncMock(return_value=result))
    reader = EnergyBodyReader()
    try:
        out = await reader.extract(
            SimpleNamespace(source=SimpleNamespace(source_id="nist_news"), message=m), record
        )
        assert out.diagnostics["outcome"] == "FULL"
        assert out.diagnostics["publisher_published_at"] is None
        assert out.diagnostics["publisher_time_precision"] == "day"
    finally:
        await reader.close()
