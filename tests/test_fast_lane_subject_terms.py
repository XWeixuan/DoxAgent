import pytest

from doxagent.message_bus_v2.relevance import match_rules
from doxagent.message_bus_v2.schema import RawMessageInput
from scripts.ops.configure_fast_lane_subject_terms import COMPANIES, NEW_TICKERS, rules


def matches(ticker, text):
    message = RawMessageInput(title=text, url="https://example.test/news/1", raw_payload={})
    return match_rules({"en": rules(ticker)}, "en", message)


@pytest.mark.parametrize(
    "ticker,name",
    [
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


def test_configuration_changes_only_four_new_massive_maps_and_is_idempotent(tmp_path):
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
        configure(repo, apply=True)
        for ticker in NEW_TICKERS:
            revision, terms = service.get(ticker)
            assert revision == before[ticker][0] + 1
            prior = before[ticker][1].model_dump(exclude={"expected_revision", "massive_l2"})
            assert terms.model_dump(exclude={"expected_revision", "massive_l2"}) == prior
            assert terms.massive_l2["en"] == rules(ticker)
        for ticker in set(COMPANIES) - NEW_TICKERS:
            assert service.get(ticker) == before[ticker]
        assert service.get("MU") == before["MU"]
        assert not any(row["changed"] for row in configure(repo, apply=True).values())
    finally:
        repo.close()


@pytest.mark.parametrize("ticker", NEW_TICKERS)
@pytest.mark.parametrize("field", ["title", "summary", "body"])
def test_new_tickers_recall_bare_code_in_each_field(ticker, field):
    message = RawMessageInput(
        url="https://example.test/news", raw_payload={}, **{field: ticker + " announces results"}
    )
    assert match_rules({"en": rules(ticker)}, "en", message)
    assert not matches(ticker, "prefix" + ticker + "suffix")


@pytest.mark.parametrize(
    "ticker,name",
    [
        ("ANNX", "Annexon"),
        ("ANNX", "Annexon Biosciences"),
        ("ORKA", "Oruka"),
        ("ORKA", "Oruka Therapeutics"),
        ("MNOV", "MediciNova"),
        ("MNOV", "Medici Nova"),
        ("BIOA", "BioAge"),
        ("BIOA", "BioAge Labs"),
    ],
)
def test_new_names_in_summary(ticker, name):
    message = RawMessageInput(
        url="https://example.test/news", raw_payload={}, summary=name + " reports results"
    )
    assert match_rules({"en": rules(ticker)}, "en", message)
