import importlib.util
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.public_listing import (
    RECIPES,
    ListingAdapter,
    endpoint_units,
    parse_listing,
)
from doxagent.message_bus_v2.space_sources import (
    CATALOG,
    FCC_QUERIES,
    SOURCES,
    endpoint_recipes,
    initial_sources,
    subscription_ids,
)
from doxagent.message_bus_v2.technology_sources import Capture

FIX = Path(__file__).parent / "fixtures/space"
NOW = datetime(2026, 12, 7, tzinfo=UTC)


@pytest.mark.parametrize(
    "sid,index,file,count",
    [
        ("sda_news_releases", 0, "sda.json", 3),
        ("via_satellite", 0, "via.json", 3),
        ("lightreading_satellite", 0, "lightreading.json", 4),
        ("fierce_network_d2d", 0, "fierce.json", 3),
        ("att_news", 0, "att.html", 3),
        ("blueorigin_news", 0, "blue.html", 3),
        ("asts_commercial_newsrooms", 0, "sce.html", 3),
        ("asts_commercial_newsrooms", 1, "vodafone.json", 3),
        ("asts_commercial_newsrooms", 2, "rakuten.html", 3),
        ("asts_commercial_newsrooms", 3, "firefly.json", 3),
        ("asts_commercial_newsrooms", 4, "verizon.json", 3),
        ("advancedtv_asts", 0, "advanced.json", 3),
        ("spaceflightnow_asts", 0, "spaceflight.html", 3),
    ],
)
def test_captured_native_contracts_and_scope(sid, index, file, count):
    rows = parse_listing(
        RECIPES[sid][index], SOURCES[sid], (FIX / file).read_text(encoding="utf8"), NOW
    )
    assert len(rows) == count
    assert len({x.url for x in rows}) == count
    assert all(SOURCES[sid].accepts(x.url) for x in rows)
    assert not any("unrelated" in x.url for x in rows)
    if sid in {"att_news", "blueorigin_news"}:
        assert all(x.publication_time_basis == "UNKNOWN_FIRST_SEEN" for x in rows)
    if sid == "asts_commercial_newsrooms" and index in {0, 1, 2}:
        assert all(x.publication_time_basis == "DATE" for x in rows)


def definition():
    return next(s for s in initial_sources() if s.source_id == "fcc_space_filings")


def icfs_recipe():
    return endpoint_recipes(definition(), SimpleNamespace(source_parameters=FCC_QUERIES["ASTS"]))[4]


def field(value):
    return {
        "isFieldReadable": True,
        "display_value": value,
        "label": "Public field",
        "value": value,
    }


def icfs_raw(status="Granted", stamp="2026-12-01 12:00:00"):
    row = {
        "number": field("SAT-TEST-001"),
        "status": field(status),
        "sys_updated_on": field(stamp),
        "applicant_name": field("Example Company"),
    }
    return json.dumps({"fcc_rows": [row, dict(row)], "license_summary": None})


def test_icfs_state_identity_semantics_and_duplicate_rows():
    recipe = icfs_recipe()

    def p(s, t):
        return parse_listing(recipe, SOURCES["fcc_space_filings"], icfs_raw(s, t), NOW)

    a, b, c = p("Granted", "t1"), p("Granted", "t2"), p("Withdrawn", "t2")
    assert len(a) == 1
    assert a[0].raw_payload["content_hash"] == b[0].raw_payload["content_hash"]
    assert a[0].raw_payload["content_hash"] != c[0].raw_payload["content_hash"]
    assert a[0].url.endswith("number=SAT-TEST-001")
    assert a[0].publication_time_basis == "UNKNOWN_FIRST_SEEN"


@pytest.mark.parametrize("entry", ["edocs", "ecfs", "icfs"])
def test_query_limit_applies_at_runtime_and_binding_validation(entry):
    s = definition()
    cfg = {**FCC_QUERIES["ASTS"], entry + "_queries": ["a", "b", "c"]}
    with pytest.raises(ValueError, match="maximum_2"):
        endpoint_recipes(s, SimpleNamespace(source_parameters=cfg))
    assert s.parameter_schema["properties"][entry + "_queries"]["maxItems"] == 2


def test_fcc_units_are_isolated_per_ticker_entry_query():
    s = definition()
    a = endpoint_units(s, SimpleNamespace(ticker="ASTS", source_parameters=FCC_QUERIES["ASTS"]))
    b = endpoint_units(s, SimpleNamespace(ticker="RKLB", source_parameters=FCC_QUERIES["RKLB"]))
    assert len(a) == len(b) == 6 and not (a.keys() & b.keys())


def test_council_ignored_filter_is_not_accepted_and_rss_only_space():
    with pytest.raises(ValueError, match="filter_not_applied"):
        parse_listing(
            RECIPES["eu_council_space"][0],
            SOURCES["eu_council_space"],
            "<article><h1>Unfiltered headlines</h1></article>",
            NOW,
        )
    from doxagent.message_bus_v2.technology_sources import parse_listing as parse_feed

    rows = parse_feed(
        SOURCES["eu_council_space"],
        (FIX / "eu.xml").read_text(encoding="utf8"),
        SOURCES["eu_council_space"].urls[0],
        NOW,
    )
    assert len(rows) == 3 and all(x.publication_time_basis == "UNKNOWN_FIRST_SEEN" for x in rows)


def test_new_sources_cadence_collection_granularity_and_ast_portfolio():
    from doxagent.message_bus_v2.manifests import initial_sources as all_sources

    assert len(CATALOG) == 12 and len(RECIPES["asts_commercial_newsrooms"]) == 5
    assert len(RECIPES["via_satellite"]) == 3
    assert all(s.default_polling_config.target_interval_seconds == 20 for s in initial_sources())
    ids = subscription_ids(all_sources(), "ASTS")
    assert {
        "yahoo_finance_news",
        "reuters_site_search",
        "corporate_ir_press_releases",
        "spacenews_rss",
        "aviationweek_rocketlab",
    } <= ids
    assert {s.source_id for s in CATALOG} - {"eu_council_space","telecoms_satellite","via_satellite"} <= ids
    assert not ({"eu_council_space","telecoms_satellite","via_satellite"} & ids)
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints

    assert {s.endpoint_id for s in initial_endpoints() if s.owner_ticker == "ASTS"} == {
        "asts.press",
        "asts.custom",
    }


def test_configuration_preserves_rklb_other_bindings_terms_and_lifecycle(tmp_path):
    from doxagent.message_bus_v2.manifests import initial_sources as all_sources
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.service import MessageBusV2Service

    p = Path(__file__).parents[1] / "scripts/ops/configure_asts_sources.py"
    spec = importlib.util.spec_from_file_location("asts_config", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    repo = MessageBusV2Repository(tmp_path / "bus.db")
    bus = MessageBusV2Service(repo)
    try:
        for s in all_sources():
            bus.register_source(s)
        old = bus.configure_binding(
            ticker="RKLB", source_id="aviationweek_rocketlab", actor=UpdateActor.SYSTEM
        )
        first = mod.configure(bus)
        bindings = [b.model_dump(mode="json") for b in repo.list_bindings(ticker="ASTS")]
        assert mod.configure(bus) == first
        assert bindings == [b.model_dump(mode="json") for b in repo.list_bindings(ticker="ASTS")]
        assert repo.get_binding(old.binding_id) == old
        assert repo.get_ticker_state("ASTS") is None
        assert repo.get_binding("ASTS:via_satellite") is None
        assert repo.get_binding("ASTS:corporate_ir_press_releases").source_parameters[
            "endpoint_ids"
        ] == ["asts.press", "asts.custom"]
        assert repo.get_binding("RKLB:fcc_space_filings").source_parameters == FCC_QUERIES["RKLB"]
    finally:
        repo.close()


@pytest.mark.asyncio
async def test_ecfs_missing_express_text_is_partial_not_full_metadata():
    from doxagent.message_bus_v2.space_body import fcc_body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    data = {"id_submission": "123", "express_comment": 1, "documents": []}
    job = SimpleNamespace(
        message=SimpleNamespace(
            title="Public comment", raw_payload={"fcc_system": "ECFS", "fcc_record": data}
        )
    )
    http = SimpleNamespace(fetch=AsyncMock(return_value=Capture(200, "url", json.dumps(data), {})))
    rec = MediaEnrichmentRecord(
        "r",
        "m",
        "fcc_space_filings",
        "ASTS",
        "Public comment",
        "",
        "https://www.fcc.gov/ecfs/document/123/1",
    )
    result = await fcc_body(http, SOURCES["fcc_space_filings"], job, rec)
    assert result.diagnostics["outcome"] == "PARTIAL" and not result.content


@pytest.mark.asyncio
async def test_icfs_body_expands_actual_public_record_without_claiming_pdf_scope():
    from doxagent.message_bus_v2.space_body import fcc_body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    fields = {
        "number": {"label": "File number", "display_value": "SAT-TEST-001"},
        "status": {"label": "Status", "display_value": "Granted"},
        "last_action_date": {"label": "Action date", "display_value": "2026-12-06"},
    }
    job = SimpleNamespace(
        message=SimpleNamespace(
            title="FCC status",
            raw_payload={"fcc_system": "ICFS", "fcc_record": {"public_summary": {}}},
        )
    )
    http = SimpleNamespace(
        fetch=AsyncMock(
            return_value=Capture(
                200, "url", json.dumps({"result": {"found": True, "summary": fields}}), {}
            )
        )
    )
    rec = MediaEnrichmentRecord(
        "r",
        "m",
        "fcc_space_filings",
        "ASTS",
        "FCC status",
        "",
        "https://fccprod.servicenowservices.com/icfs?id=ibfs_application_summary&number=SAT-TEST-001",
    )
    result = await fcc_body(http, SOURCES["fcc_space_filings"], job, rec)
    assert result.diagnostics["outcome"] == "FULL"
    assert result.diagnostics["content_scope"] == "ICFS_PUBLIC_STATUS_RECORD"
    assert "2026-12-06" in result.content


@pytest.mark.asyncio
async def test_status_baseline_is_silent_then_only_semantic_update_emits(monkeypatch):
    from doxagent.message_bus_v2 import space_http

    @asynccontextmanager
    async def permit():
        yield

    raw = [icfs_raw()]

    async def capture(*a, **kw):
        return Capture(201, icfs_recipe().url, raw[0], {})

    monkeypatch.setattr(space_http, "fetch_listing", capture)
    adapter = ListingAdapter(SimpleNamespace(), SimpleNamespace())
    c = SimpleNamespace(
        source=definition(),
        checkpoint={},
        requested_at=NOW,
        request_permit=permit,
        binding=SimpleNamespace(ticker="ASTS"),
        ticker="ASTS",
        force_refresh=False,
        acquisition_unit="HEAD",
    )
    a = await adapter._one(c, icfs_recipe(), shared=False)
    assert not a.failures and not a.messages and a.acquisition_metadata["status_baseline_only"]
    c.checkpoint = a.next_checkpoint
    raw[0] = icfs_raw(stamp="different technical time")
    b = await adapter._one(c, icfs_recipe(), shared=False)
    assert not b.failures and not b.messages
    c.checkpoint = b.next_checkpoint
    raw[0] = icfs_raw(status="Withdrawn")
    d = await adapter._one(c, icfs_recipe(), shared=False)
    assert not d.failures and len(d.messages) == 1


def test_lightreading_keeps_body_outside_teaser():
    from doxagent.content_enrichment.quality import choose_candidate
    from doxagent.message_bus_v2.space_inspection import inspect_lightreading

    title = "Satellite operator signs important launch agreement"
    body = "The binding contract includes launch milestones and satellite deployment terms. " * 40
    raw = (
        '<html><head><link rel="canonical" href="https://www.lightreading.com/satellite/test"></head><body><article><h1>'
        + title
        + '</h1><p>Teaser only.</p></article><div class="ArticleBase-BodyContent_Article"><p>'
        + body
        + "</p></div></body></html>"
    )
    c, out, _ = choose_candidate(
        inspect_lightreading(raw, "https://www.lightreading.com/satellite/test", title), title
    )
    assert out == "FULL" and "binding contract" in c.text and len(c.text) > 2500


@pytest.mark.asyncio
async def test_icfs_uses_native_flat_readonly_form_paginates_and_caches_only_bootstrap():
    from doxagent.message_bus_v2.space_icfs import ADVANCED, capture
    from doxagent.message_bus_v2.space_sources import ICFS

    forms = []
    calls = []
    defaults = {
        k: ""
        for k in [
            "number",
            "call_sign",
            "applicant_name",
            "applicant_frn.u_frn",
            "applicant_frn",
            "status",
            "date_from",
            "date_to",
        ]
    }

    async def fetch(url, spec, **kwargs):
        calls.append(url)
        if url == ICFS + "/icfs":
            return Capture(200, url, "<script>window.g_ck = 'test-guest-csrf';</script>", {})
        if "/sp/page?" in url:
            return Capture(
                200,
                url,
                json.dumps(
                    {
                        "widget": {
                            "id": "ibfs-advanced-search",
                            "client_script": "c.form = " + json.dumps(defaults) + ";",
                        }
                    }
                ),
                {},
            )
        assert kwargs["method"] == "POST"
        assert kwargs["headers"]["X-UserToken"] == "test-guest-csrf"
        body = kwargs["json_body"]
        if url.endswith(ADVANCED):
            forms.append(body)
            assert body["form"] == {**defaults, "call_sign": "S3065"}
            assert body["getResults"] is True and "data" not in body and "input" not in body
            return Capture(
                201,
                url,
                json.dumps(
                    {
                        "result": {
                            "data": {
                                "all_queries": {"query": "call_sign=S3065"},
                                "search_results": {
                                    "id": "ibfs-public-data-table_v2",
                                    "sys_id": "test-table",
                                    "options": {"query": "call_sign=S3065"},
                                },
                            }
                        }
                    }
                ),
                {},
            )
        if url.endswith("test-table"):
            assert body["window_size"] == 100
            return Capture(
                201,
                url,
                json.dumps(
                    {
                        "result": {
                            "data": {"list": [{"number": field(str(body["p"]))}], "num_pages": 2}
                        }
                    }
                ),
                {},
            )
        raise AssertionError(url)

    # Use FRN query to omit the separately verified callsign summary request.
    recipe = icfs_recipe()
    adapter = SimpleNamespace(http=SimpleNamespace(), _fetch=fetch)
    from unittest.mock import patch

    with patch(
        "doxagent.message_bus_v2.space_icfs.public_summary",
        return_value={"number": {"display_value": "S3065"}},
    ):
        # The summary uses the same public page protocol, so supply its shape too.
        first = await capture(adapter, recipe, SOURCES["fcc_space_filings"])
        second = await capture(adapter, recipe, SOURCES["fcc_space_filings"])
    assert len(forms) == 1
    assert len(json.loads(first.text)["fcc_rows"]) == 2
    assert len(json.loads(second.text)["fcc_rows"]) == 2
    assert calls.count(ICFS + "/icfs") == 1
    assert sum(u.endswith("test-table") for u in calls) == 4


@pytest.mark.asyncio
async def test_ecfs_downloads_current_detail_attachment_not_obsolete_listing_viewer(monkeypatch):
    from doxagent.message_bus_v2 import space_body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    listing = {
        "id_submission": "123",
        "documents": [{"src": "https://www.fcc.gov/ecfs/file/download/old-viewer"}],
    }
    url = "https://files.fcc.gov/ecfs/download/test-document"
    detail = {**listing, "documents": [{"src": url, "filename": "Authorization.pdf"}]}
    calls = []

    async def fetch(target, spec, **kwargs):
        calls.append(target)
        if target.endswith("/filings/123"):
            return Capture(200, target, json.dumps(detail), {})
        assert target == url and kwargs["binary"] is True
        return Capture(200, target, "", {}, raw_bytes=b"%PDF-1.7\nfixture")

    monkeypatch.setattr(
        space_body,
        "pdf_text",
        lambda b: (
            "Approved authorization: twenty satellites, explicit orbital parameters and conditions."
        ),
    )
    job = SimpleNamespace(
        message=SimpleNamespace(
            title="Official authorization",
            raw_payload={"fcc_system": "ECFS", "fcc_record": listing},
        )
    )
    rec = MediaEnrichmentRecord(
        "r",
        "m",
        "fcc_space_filings",
        "ASTS",
        "Official authorization",
        "",
        "https://www.fcc.gov/ecfs/document/123/1",
    )
    result = await space_body.fcc_body(
        SimpleNamespace(fetch=fetch), SOURCES["fcc_space_filings"], job, rec
    )
    assert result.diagnostics["outcome"] == "FULL" and len(calls) == 2
    assert "twenty satellites" in result.content
    assert result.diagnostics["documents"][0]["url"] == url


@pytest.mark.asyncio
async def test_ir_rejects_third_party_promotions_even_when_tagged_asts():
    from doxagent.message_bus_v2.corporate_ir.astspacemobile import body
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    title = "VLEO Satellite Investment Forecast to Nearly Double"
    payload = {
        "qmcistory": {
            "qmnews": {
                "qmstory": {
                    "qmheadline": title,
                    "qmtopics": {"qmsymbol": ["ASTS"]},
                    "qmtext": "Paid independent market commentary and marketing.",
                }
            }
        }
    }
    reader = SimpleNamespace(
        http=SimpleNamespace(
            fetch=AsyncMock(return_value=SimpleNamespace(status=200, body=json.dumps(payload)))
        )
    )
    msg = SimpleNamespace(title=title, raw_payload={"guid": "123"})
    rec = MediaEnrichmentRecord(
        "r",
        "m",
        "corporate_ir_press_releases",
        "ASTS",
        title,
        "",
        "https://feeds.issuerdirect.com/news-release.html?newsid=123&symbol=ASTS",
    )
    result = await body(reader, None, SimpleNamespace(message=msg), rec)
    assert result.diagnostics["outcome"] == "UNAVAILABLE" and not result.content
    assert result.reason == "asts_ir_not_company_release"


@pytest.mark.parametrize("ticker,sid", [("ASTS", "lightreading_satellite"), ("ACHR", "faa_press_releases")])
def test_supplied_terms_enable_existing_bindings_preserve_massive_and_do_not_start(
    tmp_path, monkeypatch, ticker, sid
):
    import hashlib

    from doxagent.message_bus_v2.manifests import initial_sources as all_sources
    from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.service import MessageBusV2Service

    path = Path(__file__).parents[1] / "scripts/ops/apply_asts_achr_monitoring_terms.py"
    loader = importlib.util.spec_from_file_location("asts_terms", path)
    mod = importlib.util.module_from_spec(loader)
    loader.loader.exec_module(mod)
    value = {
        "ticker": ticker,
        "expected_revision": 0,
        "x_accounts": ["ast_spacemobile"],
        "l1_concepts": [{"concept_id": "company", "expressions": {"en": "Company"}}],
        "l2": {"en": {"groups": [{"id": "normal", "any": [{"literal": "Company"}]}]}},
        "massive_l2": {
            "en": {"groups": [{"id": "specific", "any": [{"regex": "Company.*satellite"}]}]}
        },
        "definition": {"relevant": "Material company news", "irrelevant": "Unrelated news"},
    }
    raw = json.dumps(value).encode()
    (tmp_path / (ticker + ".json")).write_bytes(raw)
    monkeypatch.setitem(mod.DIGESTS, ticker, hashlib.sha256(raw).hexdigest())
    repo = MessageBusV2Repository(tmp_path / "bus.db")
    bus = MessageBusV2Service(repo)
    try:
        for s in all_sources():
            bus.register_source(s)
        bus.configure_binding(
            ticker=ticker,
            source_id=sid,
            enabled=False,
            polling={"enabled": False},
            actor=UpdateActor.SYSTEM,
        )
        bus.update_source(sid, {"enabled": False}, actor=UpdateActor.SYSTEM)
        first = mod.apply_terms(
            bus, tmp_path, tmp_path / "backup.json", tickers=(ticker,), apply=True
        )
        current = MonitoringTermsService(repo).get(ticker)
        assert first[ticker]["semantic_equal"] and current[0] == 1
        assert current[1].massive_l2 != current[1].l2
        assert bus.require_source(sid).enabled and repo.get_binding(ticker + ":" + sid).enabled
        assert repo.get_binding(ticker + ":" + sid).polling.enabled
        assert repo.get_ticker_state(ticker) is None
        second = mod.apply_terms(
            bus, tmp_path, tmp_path / "backup.json", tickers=(ticker,), apply=True
        )
        assert second[ticker]["revision"] == 1 and not second[ticker]["switch_changes"]
    finally:
        repo.close()
