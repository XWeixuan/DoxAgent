from datetime import UTC, datetime
from pathlib import Path

import pytest

from doxagent.message_bus_v2 import index_changes as source
from doxagent.message_bus_v2.body_results import article_key
from doxagent.message_bus_v2.public_listing import endpoint_units

NOW = datetime(2026, 12, 30, tzinfo=UTC)
GNW = Path(__file__).parent / "fixtures/index_changes/gnw.html"


@pytest.mark.parametrize(
    "title,wanted",
    [
        ("Acme to Join the S&P SmallCap 600", True),
        ("Nasdaq Announces Annual Reconstitution of the Nasdaq-100 Index", True),
        ("Changes to S&P Global Index Constituents", True),
        ("S&P Index Methodology Consultation Update", True),
        ("S&P 500 Float Adjustment", True),
        ("Acme to Replace Example in the Dow Jones Industrial Average", True),
        ("S&P Dow Jones Indices Announces Quarterly Dividend", False),
        ("Nasdaq Announces Monthly Short Interest Positions", False),
        ("Nasdaq Launches a New Index", False),
    ],
)
def test_event_filter(title, wanted):
    assert source.relevant(title) == wanted


def test_real_gnw_issuer_time_filter_and_cold_race_identity():
    recipe = source.listing_recipes()[source.ID][2]
    rows = source.parse_listing(recipe, GNW.read_text(encoding="utf8"), NOW)
    assert len(rows) == 2
    m = rows[0]
    assert m.published_at == datetime(2026, 12, 12, 1, tzinfo=UTC)
    assert m.metadata["publication_time_precision"] == "minute"
    # Listing says Dec 11 20:00 ET; URL date Dec 12 is not its publication day.
    ir = m.model_copy(
        deep=True,
        update={
            "url": "https://ir.nasdaq.com/news-releases/news-release-details/annual-index-reconstitution",
            "published_at": datetime(2026, 12, 11, 5, tzinfo=UTC),
            "publication_time_basis": "DATE",
        },
    )
    assert article_key(ir, source.ID) == article_key(m, source.ID)
    newer = ir.model_copy(update={"published_at": datetime(2027, 12, 11, 5, tzinfo=UTC)})
    assert article_key(newer, source.ID) != article_key(m, source.ID)
    different = ir.model_copy(update={"title": "Different Company Joins Nasdaq-100 Index"})
    assert article_key(different, source.ID) != article_key(m, source.ID)
    with pytest.raises(ValueError, match="issuer_mismatch"):
        source.parse_listing(
            recipe, GNW.read_text(encoding="utf8").replace("Nasdaq, Inc.", "Competitor Inc."), NOW
        )


def test_three_independent_units_and_shared_mode():
    s = source.initial_source()
    assert s.acquisition_mode.shared_distribution
    assert s.default_polling_config.target_interval_seconds == 20
    assert len(endpoint_units(s)) == 3


def test_sp_feed_publication_and_quality_filter():
    raw = """<rss><channel><item><title>Acme to Join S&amp;P 500</title>
    <link>https://www.spglobal.com/spdji/en/indexnews/acme.html</link>
    <pubDate>Mon, 28 Dec 2026 17:15:00 -0500</pubDate></item>
    <item><title>Index Launch of a New Benchmark</title>
    <link>https://www.spglobal.com/spdji/en/indexnews/new.html</link>
    <pubDate>Mon, 28 Dec 2026 17:15:00 -0500</pubDate></item></channel></rss>"""
    rows = source.parse_listing(source.listing_recipes()[source.ID][0], raw, NOW)
    assert len(rows) == 1 and rows[0].published_at.hour == 22
    assert rows[0].publication_time_basis == "EXACT"
    with pytest.raises(ValueError):
        source.parse_listing(
            source.listing_recipes()[source.ID][0], "<html>Access Denied</html>", NOW
        )


def test_existing_portfolios_only_and_biopharma_excluded(tmp_path):
    from doxagent.message_bus_v2.monitoring_terms import (
        MonitoringTermsService,
        TickerMonitoringTerms,
    )
    from scripts.ops.configure_index_changes import configure
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.sqlite3")
    try:
        for t in ("MU", "IONQ", "BHVN", "HIMS"):
            bus.start_ticker(t)
            MonitoringTermsService(repo).apply(
                TickerMonitoringTerms.model_validate(
                    {
                        "ticker": t,
                        "expected_revision": 0,
                        "l1_concepts": [{"concept_id": "company", "expressions": {"en": t}}],
                        "l2": {"en": {"groups": [{"id": "company", "any": [{"literal": t}]}]}},
                        "massive_l2": {
                            "en": {"groups": [{"id": "company", "any": [{"literal": t}]}]}
                        },
                        "definition": {"relevant": "company", "irrelevant": "unrelated"},
                    }
                ),
                actor="test",
            )
        bus.start_ticker("NWD")
        states = repo.list_ticker_states()
        out = configure(repo, apply=True)
        assert set(out["bound"]) == {"MU", "IONQ", "NWD"}
        assert not out["bound"]["NWD"]["ready"]
        assert not repo.get_binding("NWD:" + source.ID).enabled
        assert not repo.get_binding("BHVN:" + source.ID)
        assert repo.get_binding("MU:" + source.ID).polling.target_interval_seconds == 20
        assert repo.list_ticker_states() == states
        assert all(not r["created"] for r in configure(repo, apply=True)["bound"].values())
    finally:
        repo.close()

def test_real_nasdaq_table_uses_headline_not_html_link_and_keeps_day_precision():
    raw = (GNW.parent / 'nasdaq.html').read_text(encoding='utf8')
    recipe = source.listing_recipes()[source.ID][1]
    rows = source.parse_listing(recipe, raw, NOW)
    assert len(rows) == 2
    assert rows[0].title == 'Nasdaq Announces Annual Reconstitution of the Nasdaq-100 Index®'
    assert rows[0].published_at == datetime(2026, 12, 11, 5, tzinfo=UTC)
    assert rows[0].publication_time_basis == 'DATE'
    assert rows[0].metadata['publication_time_precision'] == 'day'
    gnw = source.parse_listing(source.listing_recipes()[source.ID][2], GNW.read_text(encoding='utf8'), NOW)
    assert article_key(rows[0], source.ID) == article_key(gnw[0], source.ID)
    with pytest.raises(ValueError, match='listing_missing_or_denied'):
        source.parse_listing(recipe, '<html><h1>Access denied</h1></html>', NOW)
    with pytest.raises(ValueError):
        source.parse_listing(recipe, raw.replace('Dec 11, 2026', 'Unknown date'), NOW)
