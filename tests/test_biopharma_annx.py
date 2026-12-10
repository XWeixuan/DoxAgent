import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.biopharma_disclosures import TDNET, fetch_tdnet, parse_tdnet
from doxagent.message_bus_v2.biopharma_parsers import parse_listing
from doxagent.message_bus_v2.biopharma_sources import SOURCES, listing_recipes, subscription_ids
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.message_bus_v2.technology_sources import Capture
from scripts.ops.configure_biopharma_annx_sources import configure
from tests.fixtures.message_bus_v2 import _bus

FIXTURE = Path(__file__).parent / "fixtures/biopharma_annx"
NOW = datetime(2026, 12, 11, 0, tzinfo=UTC)


def page(day="20261210", code="48750", extra=""):
    date = datetime.strptime(day, "%Y%m%d").strftime("%Y年%m月%d日")
    return (
        f'<div id="kaiji-date-1">{date}</div><table id="main-list-table"><tr>'
        f'<td class="kjTime">08:00</td><td class="kjCode">{code}</td>'
        '<td class="kjTitle"><a href="140120261112575868.pdf">'
        f"2026年12月期 第3四半期決算短信</a></td></tr></table>{extra}"
    )


@pytest.mark.parametrize("ticker", ["ANNX", "ORKA", "MNOV", "BIOA"])
def test_real_ir_shapes_and_ownership(ticker):
    spec = next(v for v in initial_endpoints() if v.owner_ticker == ticker)
    rows, _ = parse_ir(spec, (FIXTURE / (ticker.lower() + ".html")).read_text(encoding="utf8"))
    assert len(rows) == 2 and all(m.publication_time_basis == "DATE" for m in rows)
    assert all(spec.accepts_ticker(ticker) and not spec.accepts_ticker("INTC") for _ in rows)
    assert spec.parser_parameters["http_method"] == "POST"
    assert all(
        m.title
        and m.url.startswith(
            "https://" + spec.allowed_article_hosts[0] + "/news-releases/news-release-details/"
        )
        for m in rows
    )


def test_tdnet_only_exact_security_code_and_jst_minute():
    spec = SOURCES["tdnet_medicinova"]
    r = listing_recipes()[spec.source_id][0]
    raw = json.dumps([{"url": TDNET + "I_list_001_20261210.html", "html": page()}])
    m = parse_tdnet(r, raw, spec, NOW)[0]
    assert m.published_at == datetime(2026, 12, 9, 23, tzinfo=UTC)
    assert m.metadata["language"] == "ja" and m.metadata["publication_time_precision"] == "minute"
    assert m.raw_payload["security_code"] == "4875"
    for bad in ["14875", "48751", "4875A", "148750", "99990"]:
        assert parse_tdnet(r, raw.replace("48750", bad), spec, NOW) == []
    assert len(parse_tdnet(r, raw.replace("48750", "4875"), spec, NOW)) == 1
    with pytest.raises(ValueError, match="date_mismatch"):
        parse_tdnet(r, raw.replace("I_list_001_20261210", "I_list_001_20261211"), spec, NOW)


def test_tdnet_genuine_empty_day_and_broken_page_are_distinct():
    spec = SOURCES["tdnet_medicinova"]
    r = listing_recipes()[spec.source_id][0]
    empty = (FIXTURE / "tdnet-empty.html").read_text(encoding="utf8")
    assert (
        parse_tdnet(
            r, json.dumps([{"url": TDNET + "I_list_001_20261211.html", "html": empty}]), spec, NOW
        )
        == []
    )
    with pytest.raises(ValueError, match="contract_changed"):
        parse_tdnet(
            r,
            json.dumps(
                [{"url": TDNET + "I_list_001_20261211.html", "html": "<h1>Access Denied</h1>"}]
            ),
            spec,
            NOW,
        )


async def test_tdnet_reads_all_exposed_pages_without_reusing_html_or_validators():
    async def fetch(url, spec, headers):
        day = "20261211" if "20261211" in url else "20261210"
        extra = (
            "<div onclick=\"pagerLink('I_list_002_20261210.html')\">2</div>"
            if day == "20261210" and "_001_" in url
            else ""
        )
        return Capture(
            200, url, page(day, code="48750" if "_002_" in url else "99990", extra=extra), {}
        )

    adapter = SimpleNamespace(_fetch=AsyncMock(side_effect=fetch))
    recipe = listing_recipes()["tdnet_medicinova"][0]
    spec = SOURCES["tdnet_medicinova"]
    capture = await fetch_tdnet(
        adapter, recipe, spec, {"If-None-Match": "old"}, SimpleNamespace(requested_at=NOW)
    )
    assert len(json.loads(capture.text)) == 3
    assert len(parse_tdnet(recipe, capture.text, spec, NOW)) == 1
    assert all(
        "If-None-Match" not in call.kwargs["headers"] for call in adapter._fetch.await_args_list
    )
    assert len(capture.listing_captures) == 2


def test_ema_uses_publication_day_and_preserves_chmp_filter():
    recipe = listing_recipes()["ema_chmp_highlights"][0]
    rows = parse_listing(recipe, (FIXTURE / "ema.html").read_text(encoding="utf8"), NOW)
    assert rows[0].published_at.date().isoformat() == "2026-11-13"
    assert rows[0].publication_time_basis == "DATE"
    assert all("medicinal-products-human-use-chmp-" in m.url for m in rows)
    assert recipe.method == "POST" and "responsible_body%3A100002" in recipe.url
    with pytest.raises(ValueError, match="empty_or_changed"):
        parse_listing(recipe, "<article>Other committee</article>", NOW)


def test_configuration_is_idempotent_waits_for_terms_and_preserves_lifecycle(tmp_path):
    repo, bus = _bus(tmp_path / "bus.sqlite3")
    bus.start_ticker("ANNX")
    before = repo.get_ticker_state("ANNX")
    a = configure(bus)
    versions = {s.source_id: s.version for s in repo.list_sources()}
    assert set(a) == {"ANNX", "ORKA", "MNOV", "BIOA"}
    for t in a:
        ids = subscription_ids(repo.list_sources(), t)
        assert not ids.intersection(
            {
                "reuters_site_search",
                "investing_ticker_news",
                "investorshub_ticker_news",
                "barrons_ticker_news",
            }
        )
        assert ("tdnet_medicinova" in ids) == (t == "MNOV")
        assert ("ema_chmp_highlights" in ids) == (t == "ANNX")
        assert repo.get_binding(t + ":corporate_ir_press_releases").source_parameters == {
            "endpoint_ids": [t.lower() + ".press"]
        }
        assert not repo.get_binding(t + ":fda_release").enabled
    configure(bus)
    assert versions == {s.source_id: s.version for s in repo.list_sources()}
    assert repo.get_ticker_state("ANNX") == before and repo.get_ticker_state("ORKA") is None


def test_cli_reads_initialization_registry_and_writes_idempotent_receipt(tmp_path, monkeypatch):
    import sqlite3

    from scripts.ops import configure_biopharma_annx_sources as cli

    repo, _ = _bus(tmp_path / "cli.sqlite3")
    repo.close()
    control = tmp_path / "initialization.sqlite3"
    with sqlite3.connect(control) as db:
        db.executescript(
            "CREATE TABLE initialization_runs(id TEXT,ticker TEXT);"
            "CREATE TABLE ticker_operations(run_id TEXT);"
            "INSERT INTO initialization_runs VALUES('other','INTC');"
            "INSERT INTO ticker_operations VALUES('other');"
        )
    monkeypatch.setattr(
        cli,
        "DoxAgentSettings",
        lambda: SimpleNamespace(
            message_bus_v2_sqlite_path=tmp_path / "cli.sqlite3",
            ticker_initialization_control_path=control,
        ),
    )
    receipt = tmp_path / "receipt.json"
    monkeypatch.setattr("sys.argv", ["configure", "--apply", "--receipt", str(receipt)])
    cli.main()
    value = json.loads(receipt.read_text())
    assert set(value["live"]) == {"ANNX", "ORKA", "MNOV", "BIOA"}
    assert value["candidates"] == {}
    cli.main()
    assert json.loads(receipt.read_text())["live"] == value["live"]
