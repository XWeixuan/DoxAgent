from pathlib import Path

import pytest

from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.relevance import match_rules
from doxagent.message_bus_v2.schema import RawMessageInput, UpdateActor
from scripts.ops import apply_biopharma_fifth_terms as ops
from scripts.ops.configure_biopharma_fifth_sources import configure as bindings
from tests.fixtures.message_bus_v2 import _bus

INPUTS = Path(__file__).parents[1] / "scripts/ops/biopharma_fifth_monitoring_terms"


@pytest.mark.parametrize(
    "ticker,name,asset",
    [
        ("BHVN", "Biohaven Ltd.", "Opakalim Phase 3 results"),
        ("TARA", "Protara Therapeutics", "TARA-002 clinical data"),
        ("TGTX", "TG Therapeutics Inc.", "TG Cell Therapy expands operations"),
        ("IGC", "IGC Pharma Inc.", "IGC-AD1 clinical trial"),
        ("OCS", "Oculis Holding AG", "Licaminlimab clinical data"),
    ],
)
def test_supplied_identity_rules_and_substantive_field_scope(ticker, name, asset):
    value = ops.load_terms(INPUTS, ticker)

    def matches(**kw):
        return match_rules(
            value.massive_l2,
            "en",
            RawMessageInput(url="https://example.test/article", raw_payload={}, **kw),
        )

    assert matches(title=name + " announces financing")
    assert matches(body="Disclosed by " + name)
    assert matches(title="$" + ticker + " reports earnings")
    assert not matches(title=asset)
    assert not matches(title="Industry update", summary=name, body="No issuer named")
    original = ops.TickerMonitoringTerms.model_validate_json(
        (INPUTS / (ticker + ".json")).read_bytes()
    )
    assert value.model_dump(exclude={"massive_l2"}) == original.model_dump(exclude={"massive_l2"})


@pytest.mark.parametrize("fail_last", [False, True])
def test_atomic_terms_enable_only_existing_consumers_and_preserve_lifecycle(
    tmp_path, monkeypatch, fail_last
):
    repo, bus = _bus(tmp_path / "bus.sqlite3")
    try:
        bus.update_source("financial_times_massive", {"enabled": True}, actor=UpdateActor.SYSTEM)
        bindings(bus)
        bus.start_ticker("BHVN")
        snapshots = {t: repo.get_ticker_state(t) for t in ops.TICKERS}
        portfolio = {t: {b.binding_id for b in repo.list_bindings(ticker=t)} for t in ops.TICKERS}
        untouched = {
            b.binding_id: b
            for t in ops.TICKERS
            for b in repo.list_bindings(ticker=t)
            if repo.get_source(b.source_id).acquisition_mode not in ops.MODES
        }
        service = MonitoringTermsService(repo)
        if fail_last:
            original = MonitoringTermsService.apply

            def broken(self, terms, **kw):
                if terms.ticker == "OCS":
                    raise ValueError("last ticker failure")
                return original(self, terms, **kw)

            monkeypatch.setattr(MonitoringTermsService, "apply", broken)
            with pytest.raises(ValueError, match="last ticker failure"):
                ops.configure(repo, INPUTS, tmp_path / "before.json", apply=True)
            assert all(service.get(t) is None for t in ops.TICKERS)
            assert not repo.get_binding("BHVN:financial_times_massive").enabled
        else:
            out = ops.configure(repo, INPUTS, tmp_path / "before.json", apply=True)
            assert all(v["revision"] == 1 for v in out.values())
            assert all(
                repo.get_binding(t + ":financial_times_massive").enabled for t in ops.TICKERS
            )
            again = ops.configure(repo, INPUTS, tmp_path / "again.json", apply=True)
            assert all(not v["switch_changes"] and not v["terms_changed"] for v in again.values())
        assert {t: repo.get_ticker_state(t) for t in ops.TICKERS} == snapshots
        assert {
            t: {b.binding_id for b in repo.list_bindings(ticker=t)} for t in ops.TICKERS
        } == portfolio
        assert {k: repo.get_binding(k) for k in untouched} == untouched
    finally:
        repo.close()
