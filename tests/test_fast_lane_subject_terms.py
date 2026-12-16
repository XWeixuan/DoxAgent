import pytest

from doxagent.message_bus_v2.relevance import match_rules
from doxagent.message_bus_v2.schema import RawMessageInput
from scripts.ops.configure_fast_lane_subject_terms import COMPANIES, rules


def matches(ticker, text):
    message = RawMessageInput(title=text, url="https://example.test/news/1", raw_payload={})
    return match_rules({"en": rules(ticker)}, "en", message)


@pytest.mark.parametrize(
    "ticker,name",
    [
        ("ANNX", "Annexon Inc."),
        ("ANNX", "Annexon Biosciences"),
        ("ORKA", "Oruka Therapeutics"),
        ("ORKA", "Oruka"),
        ("MNOV", "MediciNova Inc."),
        ("MNOV", "Medici Nova"),
        ("BIOA", "BioAge Labs"),
        ("BIOA", "BioAge"),
        ("CGEM", "Cullinan Therapeutics, Inc."),
        ("CGEM", "Cullinan Oncology"),
        ("GPCR", "Structure Therapeutics Inc."),
        ("PRAX", "Praxis Precision Medicines"),
        ("PRAX", "Praxis Precision"),
        ("RGNX", "REGENXBIO Inc."),
        ("RGNX", "RegenX Bio"),
        ("XENE", "Xenon Pharmaceuticals Inc."),
        ("XENE", "Xenon Pharma"),
        ("ABSI", "AbSci Corporation"),
        ("IVA", "Inventiva S.A."),
        ("KOD", "Kodiak Sciences Inc."),
    ],
)
def test_explicit_company_names(ticker, name):
    assert matches(ticker, name + " announces business update")


@pytest.mark.parametrize("ticker", COMPANIES)
def test_qualified_stock_symbols_and_no_substrings(ticker):
    for text in (
        f"(Nasdaq: {ticker})",
        f"${ticker}",
        f"Trading symbol: {ticker}",
        f"${ticker.lower()}",
    ):
        assert matches(ticker, text + " reports results")
    assert not matches(ticker, "prefix" + ticker + "suffix")


@pytest.mark.parametrize(
    "ticker,text",
    [
        ("ORKA", "ORKA-001 improved skin outcomes"),
        ("BIOA", "The bioage clock predicts biological age"),
        ("CGEM", "Intel and SNOW announce an agreement"),
        ("KOD", "Kodiak Robotics launches a truck"),
        ("CGEM", "Rolls-Royce Cullinan launches a new edition"),
        ("GPCR", "A new GPCR agonist shows promise in obesity"),
        ("PRAX", "PRAX-944 and PRAX-562 are investigational products"),
        ("PRAX", "Praxis launches new engineering training"),
        ("RGNX", "A competitor reports positive gene therapy results"),
        ("XENE", "Xenon gas improves anesthesia"),
        ("ABSI", "ABSI index predicts cardiovascular risk"),
        ("IVA", "Se incrementa el IVA a productos"),
        ("IVA", "Una solución inventiva para el problema"),
        ("KOD", "KOD enzyme improves PCR amplification"),
        ("KOD", "Kodiak bears roam Alaska"),
        ("IVA", "Phase 3 MASH results announced by a competitor"),
        ("CGEM", "CD19 T-cell engagers for lupus"),
    ],
)
def test_ambiguous_short_names_and_indirect_topics_do_not_match(ticker, text):
    assert not matches(ticker, text)


def test_configuration_changes_only_eight_massive_maps_and_is_idempotent(tmp_path):
    from doxagent.message_bus_v2.monitoring_terms import (
        MonitoringTermsService,
        TickerMonitoringTerms,
    )
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from scripts.ops.configure_fast_lane_subject_terms import configure

    repo = MessageBusV2Repository(tmp_path / "bus.sqlite3")
    service = MonitoringTermsService(repo)
    try:
        for ticker in [*COMPANIES, "MU"]:
            service.apply(
                TickerMonitoringTerms.model_validate(
                    dict(
                        ticker=ticker,
                        expected_revision=0,
                        x_accounts=["retained"],
                        l1_concepts=[dict(concept_id="company", expressions={"en": "unchanged"})],
                        l2={
                            "en": {
                                "groups": [{"id": "ordinary", "any": [{"literal": "unchanged"}]}]
                            }
                        },
                        massive_l2={
                            "en": {"groups": [{"id": "broad", "any": [{"literal": "industry"}]}]}
                        },
                        definition={
                            "relevant": "unchanged relevant",
                            "irrelevant": "unchanged irrelevant",
                        },
                    )
                ),
                actor="USER",
            )
        before = {t: service.get(t) for t in [*COMPANIES, "MU"]}
        configure(repo, apply=True, backup=tmp_path / "before.json")
        for ticker in COMPANIES:
            revision, terms = service.get(ticker)
            assert revision == before[ticker][0] + 1
            prior = before[ticker][1].model_dump(exclude={"expected_revision", "massive_l2"})
            assert terms.model_dump(exclude={"expected_revision", "massive_l2"}) == prior
            assert terms.massive_l2["en"] == rules(ticker)
        assert service.get("MU") == before["MU"]
        assert not any(
            row["changed"]
            for row in configure(repo, apply=True, backup=tmp_path / "second.json").values()
        )
    finally:
        repo.close()


@pytest.mark.parametrize("ticker", COMPANIES)
def test_only_title_or_body_and_no_cross_field_identity(ticker):
    def run(**fields):
        message = RawMessageInput(url="https://example.test/item", raw_payload={}, **fields)
        return match_rules({"en": rules(ticker)}, "en", message)

    assert run(body=f"Important disclosure about ${ticker}")
    assert not run(summary=f"${ticker}", title="Industry update", body="No issuer named")
    assert not run(title="Nasdaq:", body=ticker.lower())


@pytest.mark.parametrize("fail_last", [False, True])
def test_missing_four_get_identity_terms_and_only_four_bindings(tmp_path, monkeypatch, fail_last):
    from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
    from doxagent.message_bus_v2.newswire_sources import initial_sources
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.schema import TickerMonitoringState, TickerSourceBinding
    from scripts.ops.configure_fast_lane_subject_terms import NAMES, NEWSWIRES, configure, seed

    repo = MessageBusV2Repository(tmp_path / "bus.sqlite3")
    svc = MonitoringTermsService(repo)
    try:
        for source in initial_sources():
            repo.save_source(source.model_copy(update={"delivery_mode": "production"}))
        for ticker in COMPANIES:
            repo.save_ticker_state(TickerMonitoringState(ticker=ticker, profile_version=1))
            for sid in (*NEWSWIRES, "bloomberg_massive"):
                repo.save_binding(
                    TickerSourceBinding(
                        binding_id=ticker + ":" + sid,
                        ticker=ticker,
                        source_id=sid,
                        enabled=False,
                        polling={"enabled": False},
                    )
                )
            if ticker not in NAMES:
                svc.apply(seed("ANNX").model_copy(update={"ticker": ticker}), actor="test")
        snapshots = {t: repo.get_ticker_state(t) for t in COMPANIES}
        before = {t: svc.get(t) for t in COMPANIES}
        if fail_last:
            apply = MonitoringTermsService.apply

            def broken(self, terms, **kwargs):
                if terms.ticker == "BIOA":
                    raise ValueError("last ticker failed")
                return apply(self, terms, **kwargs)

            monkeypatch.setattr(MonitoringTermsService, "apply", broken)
            with pytest.raises(ValueError, match="last ticker"):
                configure(repo, apply=True, backup=tmp_path / "backup.json")
            assert {t: svc.get(t) for t in COMPANIES} == before
            assert all(not b.enabled for b in repo.list_bindings())
        else:
            result = configure(repo, apply=True, backup=tmp_path / "backup.json")
            for t in NAMES:
                assert result[t]["seeded"] and result[t]["revision"] == 1
                assert len(result[t]["enabled_bindings"]) == 4
                assert svc.get(t)[1].massive_l2["en"] == rules(t)
                assert all(repo.get_binding(t + ":" + s).enabled for s in NEWSWIRES)
                assert not repo.get_binding(t + ":bloomberg_massive").enabled
            assert {t: repo.get_ticker_state(t) for t in COMPANIES} == snapshots
            repeat = configure(repo, apply=True, backup=tmp_path / "again.json")
            assert not any(v["changed"] or v["enabled_bindings"] for v in repeat.values())
    finally:
        repo.close()
