"""One shared index-constituent news source, on the existing HTTP FEED lanes."""

import re
import unicodedata
from dataclasses import replace
from datetime import datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from lxml import html

from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
    sha256_text,
)
from .technology_sources import TechnologySource, article

ID = "index_constituent_changes"
SP_PAGE = "https://www.spglobal.com/spdji/en/media-center/news-announcements/#indexNews"
SP_RSS = "https://www.spglobal.com/spdji/en/rss/rss-details/?rssFeedName=index-news-announcements"
NASDAQ = "https://ir.nasdaq.com/news-and-events/press-releases"
GNW = "https://www.globenewswire.com/en/search/organization/Nasdaq%CE%B4%2520Inc%C2%A7"
GNW_HTTP = GNW + "/load/more?page=1&pageSize=50"
BIO = frozenset(
    (
        "XENE RGNX PRAX CGEM SMMT IVA KOD ABSI GPCR HIMS TEM NTRA "
        "ANNX ORKA MNOV BIOA BHVN TARA TGTX IGC OCS"
    ).split()
)
HOSTS = {
    "www.spglobal.com",
    "spglobal.com",
    "ir.nasdaq.com",
    "www.globenewswire.com",
    "globenewswire.com",
}


class IndexSource(TechnologySource):
    def accepts(self, url):
        p = urlsplit(url)
        return p.scheme == "https" and not p.username and p.hostname in HOSTS


SPEC = IndexSource(
    ID,
    "Index Constituent Changes / S&P & Nasdaq",
    "spglobal.com",
    (SP_RSS, NASDAQ, GNW),
    (),
    parser="index_changes",
)


def initial_source():
    return SourceDefinition(
        source_id=ID,
        display_name=SPEC.name,
        kind=SourceKind.CRAWLER,
        adapter_ref="builtin:technology_public@1",
        content_language="en",
        acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
        entry_url=SP_PAGE,
        scheduler_group="technology.index-constituents",
        scheduler_constraints=SchedulerConstraints(
            max_concurrency=2, minimum_request_gap_seconds=0.5
        ),
        default_polling_config=PollingConfig(target_interval_seconds=20),
        default_parameters={"discovery_mode": "http_listing"},
        parameter_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {"discovery_mode": {"const": "http_listing"}},
        },
        distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True),
    )


def listing_recipes():
    from .public_listing import Listing

    # Page and RSS are currently denied on the tested normal HTTP exits. The
    # publisher's requested RSS is the selected S&P fallback, not a fake HTML
    # baseline. Failure remains visible, independently of the Nasdaq lanes.
    return {
        ID: (
            Listing(SP_RSS, SP_RSS, "index_sp_rss", rss_fallback=False, cache_diagnostic_only=True),
            Listing(
                NASDAQ,
                NASDAQ,
                "index_nasdaq",
                # Fixed listener; currently Flower Germany 2, despite its alias.
                # POST returns the uncached native listing on this tested exit.
                route="nl-standard-2",
                method="POST",
                rss_fallback=False,
                cache_diagnostic_only=True,
            ),
            Listing(GNW, GNW_HTTP, "index_gnw", rss_fallback=False, cache_diagnostic_only=True),
        )
    }


def relevant(title, summary=""):
    """Broad event recall, followed by the ticker's existing ordinary relevance."""
    text = title + " " + summary
    index = re.search(
        r"\b(?:index|indices|indexes|S&P\s*(?:(?:SmallCap|MidCap|Composite)\s*)?\d+|"
        r"Nasdaq[ -]?\d+|Dow Jones (?:Industrial|Transportation|Utility) Average)\b",
        text,
        re.I,
    )
    change = re.search(
        r"\b(?:constituents?|components?|composition|reconstitut\w*|rebalanc\w*|"
        r"add(?:ition|ed|ing|s)?|remov\w*|delet\w*|replac\w*|inclus\w*|exclus\w*|"
        r"join\w*|enter\w*|leav\w*|changes?|adjust\w*|updates?|weights?|float|"
        r"spin[ -]?off|corporate action|consultation|eligibility)\b",
        text,
        re.I,
    )
    return bool(index and change)


def nasdaq_locator(message):
    """Exact same-issuer/title/ET-day event key; no fuzzy, cross-publisher merge."""
    if message.raw_payload.get("index_issuer") != "nasdaq" or urlsplit(
        message.url
    ).hostname not in {"ir.nasdaq.com", "www.globenewswire.com", "globenewswire.com"}:
        return None
    title = unicodedata.normalize("NFKC", message.title)
    title = " ".join(title.replace("®", "").replace("™", "").split()).casefold()
    date = message.published_at.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    return "index-nasdaq:" + sha256_text(date + ":" + title)


def finish(rows, issuer, recipe):
    result = []
    for m in rows:
        if not relevant(m.title, m.summary or ""):
            continue
        m.raw_payload.update(index_issuer=issuer, listing_url=recipe.url)
        m.metadata.update(
            provider="official_index_changes",
            language="en",
            identity_evidence={"id_kind": "canonical_url", "url_kind": "article"},
        )
        if key := nasdaq_locator(m):
            m.external_id = m.source_item_key = key
            m.metadata["identity_evidence"].update(
                id_kind="stable_article",
                verified_article_aliases=[key],
                event_identity_basis="same_official_issuer_exact_title_et_day",
            )
        result.append(m)
    return result


def parse_listing(recipe, raw, now):
    rows = []
    if recipe.parser == "index_sp_rss":
        from .technology_sources import parse_listing as parse_feed

        rows = list(parse_feed(replace(SPEC, parser="rss"), raw, recipe.url, now))
        return finish(rows, "sp", recipe)
    if recipe.parser == "index_nasdaq":
        doc = html.fromstring(raw)
        cards = doc.xpath(
            '//table[contains(concat(" ",normalize-space(@class)," ")," news-releases ")]'
            '//tr[td[@data-before="Date"]]'
        )
        if not cards:
            raise ValueError("nasdaq_ir_listing_missing_or_denied")
        for card in cards:
            dates = card.xpath('./td[@data-before="Date"]')
            names = card.xpath('./td[@data-before="Title"]//a[contains(@class,"news--accordion-toggle")]')
            links = card.xpath('.//a[contains(@href,"/news-releases/news-release-details/")]')
            if not dates or not names or not links:
                raise ValueError("nasdaq_ir_title_time_or_url_missing")
            stamp = datetime.strptime(" ".join(dates[0].text_content().split()), "%b %d, %Y")
            summaries = card.xpath('.//div[contains(@class,"nir-widget--news--teaser")]')
            m = article(SPEC, urljoin(NASDAQ, links[0].get("href")), names[0].text_content(),
                        stamp.replace(tzinfo=ZoneInfo("America/New_York")).isoformat(), now,
                        summary=summaries[0].text_content() if summaries else None)
            if m:
                m.publication_time_basis = "DATE"
                m.metadata["publication_time_precision"] = "day"
                rows.append(m)
        return finish(rows, "nasdaq", recipe)
    doc = html.fromstring(raw)
    cards = doc.xpath(
        '//div[contains(concat(" ",normalize-space(@class)," ")," recentNewsH ")]'
        '//li[contains(concat(" ",normalize-space(@class)," ")," row ")]'
    )
    if not cards:
        raise ValueError("nasdaq_gnw_listing_missing_or_denied")
    for card in cards:
        sources = card.xpath('.//a[contains(@class,"sourceLink")]')
        links = card.xpath(
            './/div[contains(@class,"mainLink")]/a[contains(@href,"/news-release/")]'
        )
        stamps = card.xpath('.//div[contains(@class,"date-source")]/span[1]')
        if not sources or " ".join(sources[0].text_content().split()) != "Nasdaq, Inc.":
            raise ValueError("nasdaq_gnw_issuer_mismatch")
        if not links or not stamps:
            raise ValueError("nasdaq_gnw_title_or_time_missing")
        stamp = datetime.strptime(stamps[0].text_content().strip(), "%B %d, %Y %H:%M ET")
        summaries = card.xpath('.//div[contains(@class,"newsTxt")]')
        m = article(
            SPEC,
            urljoin(GNW, links[0].get("href")),
            links[0].text_content(),
            stamp.replace(tzinfo=ZoneInfo("America/New_York")).isoformat(),
            now,
            summary=summaries[0].text_content() if summaries else None,
        )
        if m:
            m.metadata["publication_time_precision"] = "minute"
            rows.append(m)
    return finish(rows, "nasdaq", recipe)


def body_spec(url):
    if not SPEC.accepts(url):
        raise ValueError("index_article_host_not_approved")
    host = urlsplit(url).hostname.removeprefix("www.")
    return replace(
        SPEC, domain=host, route="nl-standard-2" if host == "ir.nasdaq.com" else "direct"
    )
