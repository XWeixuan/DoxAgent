import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.content_enrichment.quality import choose_candidate, title_match
from doxagent.message_bus_v2.nuclear_health_parsers import parse_listing as parse_nh
from doxagent.message_bus_v2.nuclear_health_sources import (
    SOURCES,
    initial_sources,
    listing_recipes,
    subscription_ids,
)
from doxagent.message_bus_v2.public_listing import RECIPES
from doxagent.message_bus_v2.technology_sources import Capture

FIXTURES = Path(__file__).parent / "fixtures" / "nuclear_health"
NOW = datetime(2026, 12, 8, tzinfo=UTC)


def parse_listing(recipe, raw, now):
    spec = next(
        s for s in SOURCES.values() if any(r == recipe for r in listing_recipes()[s.source_id])
    )
    return parse_nh(recipe, spec, raw, now)


@pytest.mark.parametrize(
    "sid,index,file",
    [
        ("nucnet_news", 0, "nucnet.html"),
        ("yonhap_energy_resources", 0, "yonhap.html"),
        ("leu_nuclear_partners", 0, "oklo.html"),
        ("leu_nuclear_partners", 2, "radiant.html"),
        ("leu_nuclear_partners", 3, "antares.html"),
        ("leu_nuclear_partners", 4, "khnp.html"),
        ("interfax_rosatom", 0, "interfax.html"),
        ("cms_newsroom", 0, "cms.html"),
        ("medtech_dive_diagnostics", 0, "medtech.html"),
        ("genomeweb_news", 0, "genome.json"),
        ("acla_news", 0, "acla.json"),
        ("tem_customer_news", 0, "merck.json"),
        ("tem_customer_news", 1, "moderna.json"),
        ("ntra_customer_news", 0, "gene.html"),
        ("ntra_customer_news", 1, "roche.json"),
    ],
)
def test_real_publisher_contract(sid, index, file):
    rows = parse_listing(
        listing_recipes()[sid][index], (FIXTURES / file).read_text(encoding="utf8"), NOW
    )
    assert rows and len({m.url for m in rows}) == len(rows)
    assert all(m.title and m.url.startswith("https://") for m in rows)
    if sid == "leu_nuclear_partners" and index == 4:
        assert all(
            "nttNo=" in m.url and "pageIndex" not in m.url and "Uljin, Korea" not in m.title
            for m in rows
        )
    if index == 2 and sid == "leu_nuclear_partners":
        assert rows[0].publication_time_basis == "UNKNOWN_FIRST_SEEN"
        dated = [m for m in rows if "authorization-for-startup" in m.url]
        assert dated[0].published_at.date().isoformat() == "2026-12-04"
    if sid == "genomeweb_news":
        assert all("native_html" not in m.raw_payload for m in rows)


def test_cms_empty_report_distinct_from_invalid_html_and_version_identity():
    recipe = RECIPES["cms_medicare_coverage"][0]
    empty = {k: "nodata" for k in ("ncasCals", "ncds", "medcac", "ta", "mcdocs")}
    assert parse_listing(recipe, json.dumps(empty), NOW) == []
    with pytest.raises(ValueError):
        parse_listing(recipe, "{}", NOW)
    doc = {
        "docType": "NCD",
        "internalId": 372,
        "id": "90.2",
        "version": 2,
        "title": "Next Generation Sequencing",
        "lastUpdated": "12/07/2026",
        "whatsNew": "Revision",
    }
    rows = parse_listing(recipe, json.dumps({**empty, "ncds": [doc, {**doc, "version": 3}]}), NOW)
    assert len(rows) == 2 and {m.url.split("ncdver=")[1] for m in rows} == {"2", "3"}
    assert all(
        m.publication_time_basis == "DATE"
        and m.metadata["publisher_time_kind"] == "document_updated"
        for m in rows
    )


def test_cyrillic_title_identity_does_not_accept_unrelated():
    assert title_match(
        "Лихачев сообщил об истощении запасов топлива на ЗАЭС",
        "Лихачев сообщил об истощении запасов топлива на ЗАЭС",
    )
    assert not title_match(
        "Лихачев сообщил об истощении запасов топлива на ЗАЭС",
        "Новый диагностический тест для пациентов",
    )


def test_nucnet_paywall_preview_never_full():
    from doxagent.message_bus_v2.nuclear_health_body import inspect_nuclear_health

    title = "Nuclear energy development"
    raw = (
        "<article><h1>"
        + title
        + "</h1>"
        + ("<p>The plant project has new contracts and costs.</p>" * 30)
        + '</article><div class="paywall-box">Want to keep reading? Register free.</div>'
    )
    info = inspect_nuclear_health(
        SOURCES["nucnet_news"], raw, "https://www.nucnet.org/news/test", title
    )
    assert choose_candidate(info, title)[1:] == ("UNAVAILABLE", "subscription_required")


def test_q4_midnight_precision_and_centrus_table():
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
    from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir

    specs = {
        s.owner_ticker: s for s in initial_endpoints() if s.owner_ticker in {"LEU", "TEM", "NTRA"}
    }
    rows, _ = parse_ir(specs["LEU"], (FIXTURES / "leu-ir.html").read_text())
    assert len(rows) == 2 and rows[0].published_at.date().isoformat() == "2026-12-07"
    r = {
        "Headline": "Company announces collaboration",
        "LinkToDetailPage": "/news/test",
        "PressReleaseDate": "12/07/2026 00:00:00",
        "PressReleaseId": 2,
        "RevisionNumber": 3,
    }
    rows, _ = parse_ir(specs["TEM"], json.dumps({"GetPressReleaseListResult": [r]}))
    assert rows[0].publication_time_basis == "DATE"
    r["PressReleaseDate"] = "12/07/2026 07:30:00"
    rows, _ = parse_ir(specs["NTRA"], json.dumps({"GetPressReleaseListResult": [r]}))
    assert rows[0].publication_time_basis == "EXACT" and rows[0].published_at.hour == 12


def test_portfolios_and_shared_cadence():
    from doxagent.message_bus_v2.manifests import initial_sources as all_sources
    from doxagent.message_bus_v2.polling_cadence import source_defaults

    sources = all_sources()
    for ticker in ("LEU", "TEM", "NTRA"):
        ids = subscription_ids(sources, ticker)
        assert "corporate_ir_press_releases" in ids
        assert ("tem_customer_news" in ids) == (ticker == "TEM")
        assert ("ntra_customer_news" in ids) == (ticker == "NTRA")
    assert subscription_ids(sources, "CEG") == {"nucnet_news"}
    assert all(
        source_defaults(s).default_polling_config.target_interval_seconds == 20
        for s in initial_sources()
    )
    assert all(r.route == "sg-standard-1" for r in RECIPES["fiercebiotech_biotech"])
    assert RECIPES["fda_release"][-1].method == "POST"
    assert len(RECIPES["fda_release"]) == 9 and len(RECIPES["fiercebiotech_biotech"]) == 4


@pytest.mark.asyncio
async def test_fierce_metadata_reuse_fetches_front_and_new_uuid_immediately(monkeypatch):
    from doxagent.message_bus_v2.biopharma_http import fetch_listing
    from doxagent.message_bus_v2.biopharma_sources import SOURCES as BIO

    recipe = RECIPES["fiercebiotech_biotech"][0]
    h = SimpleNamespace()
    nodeids = ["1"]
    clock = [0.0]
    calls = []
    monkeypatch.setattr("doxagent.message_bus_v2.biopharma_http.time.monotonic", lambda: clock[0])

    async def fetch(url, *a, **kw):
        calls.append(url)
        if "/fronts/" in url:
            return Capture(
                200,
                url,
                json.dumps(
                    {"articles": [{"uuid": u, "nid": u} for u in nodeids], "pager": {"page": 1}}
                ),
                {},
            )
        u = url.rsplit("/", 1)[1]
        return Capture(
            200,
            url,
            json.dumps(
                {
                    "data": {
                        "id": u,
                        "attributes": {
                            "drupal_internal__nid": u,
                            "title": "Article " + u,
                            "path": {"alias": "/biotech/" + u},
                            "field_date_published": NOW.isoformat(),
                            "status": True,
                            "body": {"value": "DO NOT CACHE"},
                        },
                    }
                }
            ),
            {},
        )

    adapter = SimpleNamespace(
        http=h, _fetch=fetch, _fierce_public_headers={"fiercebiotech.com": (NOW, "public")}
    )
    context = SimpleNamespace(requested_at=NOW)
    first = await fetch_listing(adapter, recipe, BIO["fiercebiotech_biotech"], {}, context)
    clock[0] = 20
    nodeids.append("2")
    second = await fetch_listing(adapter, recipe, BIO["fiercebiotech_biotech"], {}, context)
    assert len([u for u in calls if "/fronts/" in u]) == 2
    assert len([u for u in calls if "/article/1" in u]) == 1
    assert len([u for u in calls if "/article/2" in u]) == 1
    assert len(first.listing_captures) == 2 and len(second.listing_captures) == 2
    assert "body" not in str(h._fierce_listing_metadata)
    clock[0] = 61
    await fetch_listing(adapter, recipe, BIO["fiercebiotech_biotech"], {}, context)
    assert len([u for u in calls if "/article/1" in u]) == 2


def test_configuration_idempotent_and_preserves_existing_ticker_ownership(tmp_path):
    from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
    from scripts.ops.configure_nuclear_health_sources import configure
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.db")
    before = {t: repo.get_ticker_state(t) for t in ("LEU", "TEM", "NTRA", "CEG")}
    first = configure(bus)
    saved = {t: [b.model_dump(mode="json") for b in repo.list_bindings(ticker=t)] for t in before}
    configure(bus)
    assert {
        t: [b.model_dump(mode="json") for b in repo.list_bindings(ticker=t)] for t in before
    } == saved
    assert all(repo.get_ticker_state(t) == v for t, v in before.items())
    assert all(MonitoringTermsService(repo).get(t) is None for t in ("LEU", "TEM", "NTRA"))
    for t in ("LEU", "TEM", "NTRA"):
        b = repo.get_binding(t + ":corporate_ir_press_releases")
        assert b.source_parameters["endpoint_ids"] == [t.lower() + ".press"]
    assert (
        "American Centrifuge Operating"
        in repo.get_binding("LEU:nrc_event_notifications").source_parameters["licensees"]
    )
    assert first["CEG"]["configured_sources"] == ["nucnet_news"]


@pytest.mark.asyncio
async def test_wordpress_body_only_downloads_selected_release_and_rejects_protected():
    from doxagent.message_bus_v2.nuclear_health_body import wordpress_body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    m = parse_listing(
        listing_recipes()["acla_news"][0], (FIXTURES / "acla.json").read_text(encoding="utf8"), NOW
    )[0]
    assert "native_html" not in m.raw_payload
    record = MediaEnrichmentRecord("t", "t", "acla_news", "TEM", m.title, "", m.url)
    data = {
        "id": int(m.raw_payload["publisher_article_id"]),
        "link": m.url,
        "title": {"rendered": m.title},
        "content": {
            "rendered": (
                "<p>Contracts for testing total $100 million "
                "and include patient safety measures.</p>"
            )
            * 20,
            "protected": False,
        },
    }
    fetch = AsyncMock(side_effect=lambda *a, **k: Capture(200, a[0], json.dumps(data), {}))
    result = await wordpress_body(
        SimpleNamespace(fetch=fetch), SOURCES["acla_news"], SimpleNamespace(message=m), record
    )
    assert result.diagnostics["outcome"] == "FULL" and "$100 million" in result.content
    assert "/posts/" + m.raw_payload["publisher_article_id"] in fetch.call_args[0][0]
    data["content"]["protected"] = True
    result = await wordpress_body(
        SimpleNamespace(fetch=fetch), SOURCES["acla_news"], SimpleNamespace(message=m), record
    )
    assert result.reason == "subscription_required" and result.content is None


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [304, 403])
async def test_fierce_revalidation_and_error_keep_real_status_without_optional_capture_crash(
    status,
):
    from contextlib import asynccontextmanager

    from doxagent.message_bus_v2.biopharma_sources import initial_sources as bio_sources
    from doxagent.message_bus_v2.public_listing import ListingAdapter
    from doxagent.message_bus_v2.technology_sources import TechnologyAdapter

    recipe = RECIPES["fiercebiotech_biotech"][1]
    http = SimpleNamespace()
    adapter = ListingAdapter(TechnologyAdapter(http), http)
    adapter._fierce_public_headers = {"fiercehealthcare.com": (NOW, "public")}
    adapter._fetch = AsyncMock(return_value=Capture(status, recipe.url, "", {}))

    @asynccontextmanager
    async def permit():
        yield

    source = next(s for s in bio_sources() if s.source_id == "fiercebiotech_biotech")
    ctx = SimpleNamespace(
        source=source,
        checkpoint={
            "listings": {
                recipe.url: {
                    "baseline": True,
                    "etag": "old",
                    "last_modified": "Mon, 07 Dec 2026 01:00:00 GMT",
                }
            }
        },
        requested_at=NOW,
        request_permit=permit,
        ticker="HIMS",
        binding=SimpleNamespace(ticker="HIMS", source_parameters={}),
        acquisition_unit="HEAD",
        window_cutoff=None,
        force_refresh=False,
        window_start=None,
        window_end=None,
        query_plan={},
    )
    result = await adapter._one(ctx, recipe, shared=False)
    assert "If-None-Match" not in adapter._fetch.call_args.kwargs["headers"]
    assert "If-Modified-Since" not in adapter._fetch.call_args.kwargs["headers"]
    if status == 304:
        assert not result.failures
    else:
        assert "public_listing_http_403" in result.failures[0].error_message
