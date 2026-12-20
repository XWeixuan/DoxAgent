import io
import json
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2 import biopharma_fifth as fifth
from doxagent.message_bus_v2.biopharma_parsers import parse_listing
from doxagent.message_bus_v2.biopharma_sources import SOURCES, initial_sources, listing_recipes
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.parsers import listing_fingerprint
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as ir_parse
from doxagent.message_bus_v2.deduplication import article_url
from doxagent.message_bus_v2.poll_trace import REQUESTS
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.scheduler import GlobalPollScheduler
from doxagent.message_bus_v2.schema import PollState, TickerSourceBinding, sha256_text
from doxagent.message_bus_v2.technology_sources import Capture
from scripts.ops import configure_biopharma_fifth_sources as cli
from tests.fixtures.message_bus_v2 import _bus

F = Path(__file__).parent / "fixtures/biopharma_fifth"
NOW = datetime(2026, 12, 21, tzinfo=UTC)


@pytest.mark.parametrize("ticker,count", [("BHVN", 2), ("TARA", 2), ("TGTX", 2), ("OCS", 2)])
def test_real_nir_layouts_and_scope(ticker, count):
    spec = next(s for s in initial_endpoints() if s.owner_ticker == ticker)
    rows, _ = ir_parse(spec, (F / (ticker.lower() + ".html")).read_text(encoding="utf8"))
    assert len(rows) == count
    assert all(m.title and m.publication_time_basis == "DATE" for m in rows)
    assert spec.target_interval_seconds == 20 and spec.parser_parameters["http_method"] == "POST"
    assert spec.accepts_ticker(ticker) and not spec.accepts_ticker("INTC")


def test_igc_is_only_category23_and_has_real_utc_publication_and_update_evidence():
    spec = next(s for s in initial_endpoints() if s.owner_ticker == "IGC")
    raw = (F / "igc.json").read_text(encoding="utf8")
    rows, _ = ir_parse(spec, raw)
    assert len(rows) == 2 and all(m.publication_time_basis == "EXACT" for m in rows)
    assert rows[0].published_at.utcoffset() == timedelta(0)
    data = json.loads(raw)
    data[0]["modified_gmt"] = "2026-12-21T01:02:03"
    updated, _ = ir_parse(spec, json.dumps(data))
    assert rows[0].url == updated[0].url and listing_fingerprint(rows[0]) != listing_fingerprint(
        updated[0]
    )
    assert updated[0].metadata["identity_evidence"]["updated_at"].endswith("Z")
    data[0]["categories"] = [999]
    with pytest.raises(ValueError, match="category_mismatch"):
        ir_parse(spec, json.dumps(data))


@pytest.mark.parametrize(
    "index,lang,host", [(0, "ko", "www.skbp.com"), (1, "ja", "www.ono-pharma.com")]
)
def test_partner_bundle_keeps_languages_dates_and_article_selectors(index, lang, host):
    recipe = listing_recipes()["bhvn_partner_news"][index]
    rows = parse_listing(
        recipe, (F / ("skbp.html" if index == 0 else "ono.html")).read_text(encoding="utf8"), NOW
    )
    assert len(rows) == 2 and rows[0].url != rows[1].url
    assert all(m.metadata["language"] == lang and host in m.url for m in rows)
    assert rows[0].published_at.utcoffset() == timedelta(hours=9)
    assert rows[0].publication_time_basis == "DATE"
    assert article_url(rows[0].url, "article") != article_url(rows[1].url, "article")
    if index == 0:
        assert "boardSeq=" in rows[0].url


def test_dart_exact_company_scope_distinct_filing_ids_and_amendments():
    recipe = listing_recipes()["dart_skbp"][2]
    data = json.loads((F / "dart.json").read_text())
    rows = parse_listing(recipe, json.dumps(data), NOW)
    assert len(rows) == 2 and rows[0].url != rows[1].url
    assert "rcpNo=" in rows[0].url and article_url(rows[0].url, "article") != article_url(
        rows[1].url, "article"
    )
    assert all(
        m.publication_time_basis == "DATE" and m.published_at.utcoffset() == timedelta(hours=9)
        for m in rows
    )
    data["list"][0]["report_nm"] = "[기재정정] " + data["list"][0]["report_nm"]
    assert parse_listing(recipe, json.dumps(data), NOW)[0].title.startswith("[기재정정]")
    data["list"][0]["corp_code"] = "00000001"
    with pytest.raises(ValueError, match="company_identity_mismatch"):
        parse_listing(recipe, json.dumps(data), NOW)
    assert parse_listing(recipe, '{"status":"013"}', NOW) == []
    with pytest.raises(ValueError, match="status_020"):
        parse_listing(recipe, '{"status":"020"}', NOW)


async def test_dart_credential_is_redacted_but_real_transport_witness_is_retained(monkeypatch):
    key = "0" * 40
    monkeypatch.setattr(fifth, "dart_key", lambda: key)
    events = []
    token = REQUESTS.set(events)

    async def fetch(url, spec, **kwargs):
        assert key in url
        events.append(
            {
                "physical_request_id": "native-api",
                "role": "listing",
                "proof_basis": "TRANSPORT_SEND",
                "request_key": sha256_text("GET:" + url),
                "response_received_at": NOW.isoformat(),
                "status_code": 200,
            }
        )
        return Capture(200, url, '{"status":"013"}', {})

    adapter = object.__new__(ListingAdapter)
    adapter._fetch = AsyncMock(side_effect=fetch)
    recipe = listing_recipes()["dart_skbp"][0]
    source = next(s for s in initial_sources() if s.source_id == "dart_skbp")
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def permit():
        yield

    context = SimpleNamespace(
        source=source,
        checkpoint={},
        requested_at=NOW,
        request_permit=permit,
        ticker="BHVN",
        binding=SimpleNamespace(source_parameters={}),
        acquisition_unit="HEAD",
        force_refresh=False,
        window_cutoff=None,
        window_start=None,
        window_end=None,
    )
    try:
        result = await adapter._one(context, recipe, shared=False)
        assert result.failures == []
        assert result.acquisition_metadata["validated_request_ids"] == ["native-api"]
        assert key not in json.dumps(result.model_dump(mode="json"))
    finally:
        REQUESTS.reset(token)

    async def broken(*args, **kwargs):
        raise RuntimeError("private url " + key)

    with pytest.raises(ValueError, match="dart_transport_RuntimeError") as error:
        await fifth.dart_request(broken, SOURCES["dart_skbp"], "list.json", {})
    assert key not in str(error.value) and error.value.__suppress_context__


async def test_dart_official_xml_body_and_company_identity(monkeypatch):
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as archive:
        archive.writestr("document.xml", (F / "dart-document.xml").read_bytes())
    monkeypatch.setattr(fifth, "dart_key", lambda: "0" * 40)

    async def fetch(url, spec, **kwargs):
        return Capture(200, url, "", {}, z.getvalue())

    source = SOURCES["dart_skbp"]
    data = json.loads((F / "dart.json").read_text())
    m = parse_listing(listing_recipes()["dart_skbp"][2], json.dumps(data), NOW)[0]
    record = SimpleNamespace(url=m.url, title=m.title)
    result = await fifth.dart_body(
        SimpleNamespace(http=SimpleNamespace(fetch=fetch)),
        source,
        SimpleNamespace(message=m),
        record,
    )
    assert result.diagnostics["outcome"] == "SHORT_FULL" and len(result.content) > 100
    assert "font-size" not in result.content and "2026-12-31" in result.content
    assert "주주" in result.content
    assert result.final_url == record.url
    record.url = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260101000001"
    with pytest.raises(ValueError, match="identity_mismatch"):
        await fifth.dart_body(
            SimpleNamespace(http=SimpleNamespace(fetch=fetch)),
            source,
            SimpleNamespace(message=m),
            record,
        )


def test_native_units_are_independent_in_real_scheduler():
    scheduler = object.__new__(GlobalPollScheduler)
    scheduler._query_plans = {}
    for sid, count in [("dart_skbp", 3), ("bhvn_partner_news", 2)]:
        source = next(s for s in initial_sources() if s.source_id == sid)
        b = TickerSourceBinding(binding_id="BHVN:" + sid, ticker="BHVN", source_id=sid)
        state = PollState(binding_id=b.binding_id, ticker="BHVN", source_id=sid)
        units = list(scheduler.work_units(source, b, state, NOW, include_all=True))
        assert len(units) == count and all(
            v[1]["acquisition_unit"].startswith("FEED:") for v in units
        )


def test_configuration_scope_missing_terms_idempotence_and_lifecycle(tmp_path):
    repo, bus = _bus(tmp_path / "bus.sqlite3")
    from doxagent.message_bus_v2.schema import UpdateActor

    bus.update_source("financial_times_massive", {"enabled": True}, actor=UpdateActor.SYSTEM)
    bus.start_ticker("BHVN")
    before = repo.get_ticker_state("BHVN")
    out = cli.configure(bus)
    versions = {s.source_id: s.version for s in repo.list_sources()}
    for t in fifth.TICKERS:
        ids = set(out[t]["bound_sources"])
        assert {
            "ema_chmp_highlights",
            "fda_release",
            "stat_biotech_trials",
            "fiercebiotech_biotech",
            "endpoints_biopharma",
        } <= ids
        assert ("dart_skbp" in ids) == (t == "BHVN") and ("bhvn_partner_news" in ids) == (
            t == "BHVN"
        )
        assert bool(
            ids
            & {
                "reuters_site_search",
                "investing_ticker_news",
                "investorshub_ticker_news",
                "barrons_ticker_news",
            }
        ) == (t == "BHVN")
        assert repo.get_binding(t + ":corporate_ir_press_releases").source_parameters == {
            "endpoint_ids": [t.lower() + ".press"]
        }
        assert not repo.get_binding(t + ":financial_times_massive").enabled
    assert (
        repo.get_binding("BHVN:investing_ticker_news")
        .source_parameters["listing_url"]
        .endswith("biohaven-pharmaceutical-holding-co-news")
    )
    cli.configure(bus)
    assert versions == {s.source_id: s.version for s in repo.list_sources()}
    assert repo.get_ticker_state("BHVN") == before and repo.get_ticker_state("OCS") is None


def test_cli_five_ticker_initialization_query_and_receipt(tmp_path, monkeypatch):
    repo, _ = _bus(tmp_path / "bus.sqlite3")
    repo.close()
    control = tmp_path / "control.sqlite3"
    with sqlite3.connect(control) as db:
        db.executescript(
            "CREATE TABLE initialization_runs(id TEXT,ticker TEXT);"
            "CREATE TABLE ticker_operations(run_id TEXT);"
        )
    monkeypatch.setattr(
        cli,
        "DoxAgentSettings",
        lambda: SimpleNamespace(
            message_bus_v2_sqlite_path=tmp_path / "bus.sqlite3",
            ticker_initialization_control_path=control,
        ),
    )
    target = tmp_path / "receipt.json"
    monkeypatch.setattr("sys.argv", ["configure", "--apply", "--receipt", str(target)])
    cli.main()
    assert set(json.loads(target.read_text())["live"]) == set(fifth.TICKERS)
