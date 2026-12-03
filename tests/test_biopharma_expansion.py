from datetime import UTC, datetime
from pathlib import Path

import pytest

from doxagent.message_bus_v2.biopharma_parsers import parse_listing
from doxagent.message_bus_v2.biopharma_sources import listing_recipes, subscription_ids
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from scripts.ops.configure_biopharma_expansion import configure
from tests.fixtures.message_bus_v2 import _bus

FIXTURES = Path(__file__).parent / "fixtures"


def test_fda_safety_reads_all_dated_rows_without_sort_assumptions():
    recipe = listing_recipes()["fda_release"][3]
    rows = parse_listing(
        recipe,
        (FIXTURES / "biopharma/fda-safety.html").read_text(encoding="utf8"),
        datetime(2026, 12, 4, tzinfo=UTC),
    )
    assert len(rows) > 10
    assert rows[0].publication_time_basis == "DATE"
    assert rows[0].published_at.date().isoformat() == "2026-11-09"
    assert all(r.url.startswith("https://www.fda.gov/drugs/") for r in rows)


def test_absci_split_date_is_real_day_not_first_seen():
    spec = next(s for s in initial_endpoints() if s.endpoint_id == "absi.press")
    rows, _ = parse_ir(spec, (FIXTURES / "corporate_ir/absi.press.txt").read_text(encoding="utf8"))
    assert rows[0].published_at.date().isoformat() == "2026-11-12"
    assert all(m.publication_time_basis == "DATE" for m in rows)


def test_euronext_company_scope_and_cet_dst_are_preserved():
    spec = next(s for s in initial_endpoints() if s.endpoint_id == "iva.euronext")
    raw = (FIXTURES / "corporate_ir/iva.euronext.txt").read_text(encoding="utf8")
    rows, _ = parse_ir(spec, raw)
    assert rows[0].published_at == datetime(2026, 11, 23, 21, 5, tzinfo=UTC)
    assert rows[0].metadata["publication_time_precision"] == "minute"
    assert rows[0].url != rows[1].url
    with pytest.raises(ValueError, match="company_scope"):
        parse_ir(spec, raw.replace("INVENTIVA", "OTHER COMPANY"))
    summer = raw.replace("23 Nov 2026", "23 Jul 2026").replace("CET", "CEST")
    assert parse_ir(spec, summer)[0][0].published_at.hour == 20


def test_four_ticker_portfolio_prepares_missing_terms_and_preserves_active_state(tmp_path):
    repo, bus = _bus(tmp_path / "bus.db")
    bus.start_ticker("IVA")
    before = repo.get_ticker_state("IVA")
    first = configure(bus)
    versions = {s.source_id: s.version for s in repo.list_sources()}
    assert set(first) == {"IVA", "KOD", "ABSI", "GPCR"}
    for ticker in first:
        ids = subscription_ids(repo.list_sources(), ticker)
        assert not ids.intersection(
            {
                "investing_ticker_news",
                "investorshub_ticker_news",
                "reuters_site_search",
                "yahoo_finance_news",
            }
        )
        assert ("barrons_ticker_news" in ids) == (ticker in {"KOD", "GPCR"})
        assert repo.get_binding(ticker + ":corporate_ir_press_releases").enabled
        assert not repo.get_binding(ticker + ":fda_release").enabled
    assert repo.get_binding("IVA:corporate_ir_press_releases").source_parameters[
        "endpoint_ids"
    ] == ["iva.press", "iva.euronext"]
    assert repo.get_ticker_state("IVA") == before
    assert repo.get_ticker_state("ABSI") is None
    configure(bus)
    assert versions == {s.source_id: s.version for s in repo.list_sources()}


async def test_ir_pdf_witnesses_preserve_frozen_result():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
    from doxagent.message_bus_v2.poll_trace import REQUESTS
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord, MediaExtractionResult

    reader = IrBodyReader(SimpleNamespace(close=AsyncMock()))
    record = MediaEnrichmentRecord(
        "r",
        "r",
        "corporate_ir_press_releases",
        "IVA",
        "Title",
        None,
        "https://inventivapharma.com/release",
    )
    original = MediaExtractionResult(
        record=record, content="Full PDF content", diagnostics={"outcome": "FULL"}
    )

    async def extract(job, rec):
        REQUESTS.get().append(
            {
                "proof_basis": "TRANSPORT_SEND",
                "request_started_at": "2026-12-04T01:00:00Z",
                "status_code": 200,
            }
        )
        return original

    reader._extract = extract
    result = await reader.extract(None, record)
    assert result.content == original.content and not original.attempts
    assert result.attempts[0].request_started_at == "2026-12-04T01:00:00Z"
