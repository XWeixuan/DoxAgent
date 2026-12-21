"""Offline contracts for the already deployed Surface source repairs."""

from contextlib import asynccontextmanager
from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.sec_edgar.latest import (
    LatestFilings,
    entry,
    initial_source,
    parse_html,
    prepare_ingress,
)
from doxagent.message_bus_v2.schema import (
    RawMessageInput, SharedPollContext, TickerSourceBinding, utc_now,
)

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "deploy/global-source-repair-20261218"
EMPTY = "<title>Latest EDGAR Filings</title><div>No matching filings.</div>"


def test_sec_terminal_page_is_empty_and_refusal_is_not_an_empty_feed():
    assert parse_html(EMPTY) == []
    for raw in [
        "<title>Access Denied</title><div>No matching filings.</div>",
        "<title>Latest EDGAR Filings</title><p>Unexpected response</p>",
        "<title>Latest EDGAR Filings</title><script>No matching filings.</script>",
    ]:
        with pytest.raises(ValueError):
            parse_html(raw)


@asynccontextmanager
async def permit():
    yield


async def test_sec_recovery_reaches_explicit_empty_tail_without_stalling():
    calls = []
    head = """<title>Latest EDGAR Filings</title><table><tr><th>Accepted</th></tr>
    <tr><td><a href="?action=getcompany&amp;CIK=999">Other Issuer (999) (Filer)</a></td></tr>
    <tr><td>8-K</td><td><a href="/Archives/edgar/data/999/000000099926000001/0000000999-26-000001-index.html">Index</a></td>
    <td>Report</td><td>2026-12-21 09:00:00</td><td>10</td><td>1</td></tr></table>"""

    class Http:
        async def get(self, url, **kwargs):
            calls.append(url)
            return 200, {}, (EMPTY if "start=" in url else head).encode()

    latest = LatestFilings(SimpleNamespace())
    latest._http = Http()
    context = SharedPollContext(
        run_id="terminal-page", source=initial_source(),
        acquisition_unit="LATEST:html", requested_at=utc_now(),
        request_permit=permit,
        bindings=[TickerSourceBinding(
            binding_id="MU:sec_edgar", ticker="MU", source_id="sec_edgar",
            source_parameters={"cik": "1"},
        )],
        checkpoint={"initialized": True, "head_keys": ["old-anchor"], "recovery_offset": 4200},
    )
    result = await latest.poll(context)
    assert len(calls) == 2 and "start=4100" in calls[1]
    assert result.window_done and result.window_coverage == "COMPLETE"
    assert not result.acquisition_metadata["recovery_pending"]
    assert result.next_checkpoint["recovery_offset"] == 0
    assert result.messages == []  # Unmonitored CIK is never distributed by title.


def test_sec_identity_rejects_accession_from_a_different_issuer():
    url = "/Archives/edgar/data/999/000000099926000001/0000000999-26-000001-index.html"
    row = entry("8-K", "Issuer", "999", url, "2026-12-21T09:00:00-05:00")
    assert row["cik"] == "0000000999"
    with pytest.raises(ValueError, match="inconsistent_cik"):
        entry("8-K", "Issuer", "1", url, "2026-12-21T09:00:00-05:00")


def test_sec_ingress_reuses_canonical_binding_and_checks_issuer_proof():
    from doxagent.message_bus_v2.sec_edgar import initial_source as canonical_source

    binding = TickerSourceBinding(
        binding_id="MU:sec_edgar", ticker="MU", source_id="sec_edgar",
        source_parameters={"cik": "999"},
    )
    repo = SimpleNamespace(
        get_source=lambda _: canonical_source(),
        get_binding=lambda _: binding,
    )
    calls = []

    class Live:
        def prepare_input(self, source, targets, messages, **kwargs):
            calls.append((source.source_id, targets, kwargs))
            return ["prepared"]

    message = RawMessageInput(
        external_id="acc", title="Issuer filing", url="https://www.sec.gov/filing.htm", raw_payload={},
        metadata={"sec_filing": {"cik": "999"}, "sec_latest": {
            "cik": "999", "accession": "acc", "target_tickers": ["MU"],
        }},
    )
    args = dict(observed_at=utc_now().isoformat(), unit="LATEST:html", admission=None)
    assert prepare_ingress(repo, Live(), initial_source(), [{"ticker": "MU"}], [message], **args) == ["prepared"]
    assert calls[0][0] == "sec_edgar" and calls[0][1] == [("MU:sec_edgar", "MU", 0)]
    changed = message.model_copy(update={"metadata": {
        **message.metadata, "sec_latest": {"cik": "1", "accession": "acc"},
    }})
    with pytest.raises(ValueError, match="issuer_proof_mismatch"):
        prepare_ingress(repo, Live(), initial_source(), [{"ticker": "MU"}], [changed], **args)


def test_sec_latest_and_submissions_share_one_material_revision(tmp_path):
    from doxagent.message_bus_v2.live import LiveQueue
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service

    repo = MessageBusV2Repository(tmp_path / "bus.sqlite3")
    bus = MessageBusV2Service(repo, enrichment_queue_enabled=True)
    bus.bootstrap()
    bus.start_ticker("MU")
    live = LiveQueue(bus).repository
    source = bus.require_source("sec_edgar")
    now = utc_now()
    filing = {"cik": "0001819994", "accession": "0001819994-26-000067"}
    message = RawMessageInput(
        external_id=filing["accession"], source_item_key=filing["accession"],
        title="Issuer — 8-K: material agreement",
        url="https://www.sec.gov/Archives/edgar/data/1819994/000181999426000067/main.htm",
        published_at=now, raw_payload={"sec_filing": filing},
        metadata={"sec_filing": filing, "sec_latest": {"channel": "html"}},
    )
    targets = [("MU:sec_edgar", "MU", 0)]
    try:
        live.accept(live.prepare_input(source, targets, [message], observed_at=now.isoformat(), unit="LATEST:html"))
        with repo._connect() as db:
            before = tuple(db.execute("SELECT article_key,input_revision,input_ref FROM live_articles").fetchone())
        submissions = message.model_copy(update={
            "title": "Issuer — 8-K: alternative list label",
            "metadata": {"sec_filing": filing},
        })
        live.accept(live.prepare_input(source, targets, [submissions], observed_at=now.isoformat(), unit="HEAD"))
        with repo._connect() as db:
            after = [tuple(row) for row in db.execute("SELECT article_key,input_revision,input_ref FROM live_articles")]
        assert after == [before]
    finally:
        repo.close()


async def test_deployed_occ_block_and_verizon_contracts():
    contract = runpy.run_path(str(PACKAGE / "verify.py"))
    contract["regression"]()
    await contract["verizon_regression"]()


def test_deployed_cse_cold_refusal_uses_one_bounded_repair():
    runpy.run_path(str(PACKAGE / "verify_cse.py"))


def test_repaired_ir_defaults_preserve_newer_endpoints_and_polling():
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints

    rows = {row.endpoint_id: row for row in initial_endpoints()}
    assert rows["leu.press"].parser_ref == "q4"
    assert rows["leu.press"].method == "json"
    assert "PressRelease.svc" in rows["leu.press"].entry_url
    for name in ["cohr.corporate", "cohr.financial", "rklb.ir", "xene.press", "kod.press"]:
        assert rows[name].parser_parameters["http_route"] == "de-standard-1"
    assert rows["rklb.ir"].parser_parameters["http_rss_race"]
    assert rows["igc.press"].owner_ticker == "IGC"  # Latest main's fifth biopharma batch.
    assert rows["apld.press"].target_interval_seconds == 20


def test_approved_investing_locators_do_not_need_a_missing_binding_override():
    from doxagent.message_bus_v2.market_locators import VERIFIED_TICKER_PAGES

    pages = VERIFIED_TICKER_PAGES["investing"]
    assert pages["ORKA"].endswith("/arca-biopharma-news")
    assert pages["BIOA"].endswith("/bioage-labs-inc-news")
