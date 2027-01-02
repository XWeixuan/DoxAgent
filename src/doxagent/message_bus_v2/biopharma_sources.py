"""Biopharma recipes on the existing publisher HTTP, scheduling and BODY lanes."""

from dataclasses import dataclass

from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SearchPolicy,
    SourceActivationWindow,
    SourceDefinition,
    SourceKind,
)
from .technology_sources import TechnologySource

TICKERS = ("XENE", "RGNX", "PRAX", "CGEM", "SMMT")
EXPANSION_TICKERS = ("IVA", "KOD", "ABSI", "GPCR")
FDA_CALENDAR = "https://www.fda.gov/datatables-json/advisory-committee-calendar-json"
AES_EMBED = (
    "https://fuse.fusesearch.app/api/1/views/fgjcnalwpsvtsmopnhsw.js"
    "?element_id=sjview_fgjcnalwpsvtsmopnhsw"
)
AES_PAGE = "https://aesnet.org/education/annual-meeting/aes-abstract-search"


@dataclass(frozen=True)
class BiopharmaSource(TechnologySource):
    mode: AcquisitionMode = AcquisitionMode.BY_DISTRIBUTION

    def accepts(self, url):
        from urllib.parse import urlsplit

        if self.source_id == "bhvn_partner_news":
            p = urlsplit(url)
            return p.scheme == "https" and not p.username and p.hostname in {"www.skbp.com", "www.ono-pharma.com"}
        if self.source_id == "akeso_press_releases" and urlsplit(url).hostname in {
            "prnewswire.com",
            "www.prnewswire.com",
        }:
            return urlsplit(url).scheme == "https" and not urlsplit(url).username
        if self.source_id == "fiercebiotech_biotech" and urlsplit(url).hostname in {"www.fiercehealthcare.com","fiercehealthcare.com"}:
            return urlsplit(url).scheme == "https" and not urlsplit(url).username
        if self.source_id == "fda_release" and urlsplit(url).hostname in {"www.federalregister.gov","federalregister.gov"}:
            return urlsplit(url).scheme == "https" and not urlsplit(url).username
        return super().accepts(url)


from .biopharma_disclosures import EMA, TDNET
from .biopharma_fifth import DART_FEEDS, SKBP, ONO
from .biopharma_sixth import EURONEXT as PHAR_EURONEXT, RECALLS, RECALL_API

CATALOG = (
    BiopharmaSource("euronext_pharming", "Euronext / Pharming Company Announcements (PHAR)",
                    "live.euronext.com", (PHAR_EURONEXT,), ("PHAR",), parser="bio_phar_euronext",
                    route="us-standard-5", mode=AcquisitionMode.BY_TICKER),
    BiopharmaSource("dart_skbp", "DART / SK Biopharmaceuticals Material Disclosures (BHVN)",
                    "fss.or.kr", DART_FEEDS, ("BHVN",), language="ko", parser="bio_dart", mode=AcquisitionMode.BY_TICKER),
    BiopharmaSource("bhvn_partner_news", "BHVN / Partner & Sales Channel News (SKBP, Ono)",
                    "skbp.com", (SKBP, ONO), ("BHVN",), language="ko", parser="bio_bhvn_partners", mode=AcquisitionMode.BY_TICKER),
    BiopharmaSource("tdnet_medicinova", "JPX / TDnet — MediciNova 4875 (MNOV)", "release.tdnet.info",
                    (TDNET + "I_main_00.html",), ("MNOV",), language="ja", parser="bio_tdnet", mode=AcquisitionMode.BY_TICKER),
    BiopharmaSource("ema_chmp_highlights", "EMA / CHMP Meeting Highlights", "ema.europa.eu",
                    (EMA,), ("ANNX", "BHVN", "TARA", "TGTX", "IGC", "OCS"), parser="bio_ema_chmp", mode=AcquisitionMode.BY_TICKER),
    BiopharmaSource(
        "fda_release",
        "FDA / Approvals, Biologics, Advisory Calendar & Safety",
        "fda.gov",
        (
            "https://www.fda.gov/drugs/news-events-human-drugs/notable-approvals-drugs",
            "https://www.fda.gov/vaccines-blood-biologics/news-events-biologics/whats-new-biologics",
            "https://www.fda.gov/advisory-committees/advisory-committee-calendar",
            "https://www.fda.gov/drugs/drug-safety-and-availability/drug-safety-communications",
            "https://www.fda.gov/drugs/human-drug-compounding/compounding-risk-alerts",
            "https://www.fda.gov/news-events/fda-newsroom/press-announcements",
            "https://www.fda.gov/drugs/human-drug-compounding/human-drug-compounding-policies-and-rules",
            "https://www.fda.gov/drugs/cancer-approvals/oncology-cancerhematologic-malignancies-approval-notifications",
            "https://www.fda.gov/medical-devices/medical-devices-news-and-events/cdrh-new-news-and-updates",
            RECALLS,
        ),
        TICKERS,
        parser="bio_fda",
    ),
    BiopharmaSource(
        "endpoints_biopharma",
        "Endpoints / News",
        "endpoints.news",
        ("https://endpoints.news/news/",),
        TICKERS,
        parser="bio_endpoints",
    ),
    BiopharmaSource(
        "fiercebiotech_biotech",
        "Fierce Biotech & Healthcare",
        "fiercebiotech.com",
        ("https://www.fiercebiotech.com/biotech", "https://www.fiercehealthcare.com/telehealth",
         "https://www.fiercebiotech.com/medtech", "https://www.fiercehealthcare.com/ai-and-machine-learning"),
        TICKERS,
        route="sg-standard-1",
        parser="bio_fierce",
    ),
    BiopharmaSource(
        "stat_biotech_trials",
        "STAT / Biotech, Clinical Trials & Telehealth",
        "statnews.com",
        (
            "https://www.statnews.com/topic/biotech/",
            "https://www.statnews.com/topic/clinical-trials/",
            "https://www.statnews.com/topic/telehealth/",
            "https://www.statnews.com/category/health-tech/",
        ),
        TICKERS,
        parser="bio_stat",
    ),
    BiopharmaSource(
        "hkex_akeso",
        "HKEXnews / AKESO 09926 (SMMT)",
        "hkexnews.hk",
        ("https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=en",),
        ("SMMT",),
        parser="bio_hkex",
        mode=AcquisitionMode.BY_TICKER,
    ),
    BiopharmaSource(
        "akeso_press_releases",
        "Akeso / Press Releases (SMMT)",
        "akesobio.com",
        (
            "https://akesobio.com/en/media/akeso-news",
            "https://www.prnewswire.com/news/akeso%2C-inc./",
        ),
        ("SMMT",),
        parser="bio_akeso",
        mode=AcquisitionMode.BY_TICKER,
    ),
    BiopharmaSource(
        "taiho_press_releases",
        "Taiho Oncology / Press Releases (CGEM)",
        "taihooncology.com",
        ("https://www.taihooncology.com/us/news/",),
        ("CGEM",),
        parser="bio_taiho",
        mode=AcquisitionMode.BY_TICKER,
    ),
    BiopharmaSource(
        "ash_cullinan",
        "ASH / Cullinan Abstracts (CGEM)",
        "hematology.org",
        ("https://onlineprogram.hematology.org/",),
        ("CGEM",),
        parser="bio_ash",
        mode=AcquisitionMode.BY_TICKER,
    ),
    BiopharmaSource(
        "aes_abstract_search",
        "AES / Scientific Abstract Search (XENE)",
        "aesnet.org",
        (AES_PAGE,),
        ("XENE",),
        parser="bio_aes",
        mode=AcquisitionMode.BY_SEARCH,
    ),
)
SOURCES = {s.source_id: s for s in CATALOG}
WINDOWS = {
    "ash_cullinan": ("2026-12-03", "2026-12-09"),
    "aes_abstract_search": ("2026-12-07", "2026-12-07"),
}


def initial_sources():
    result = []
    for s in CATALOG:
        parameters = {"discovery_mode": "http_listing"}
        properties = {"discovery_mode": {"const": "http_listing"}}
        if s.source_id in WINDOWS:
            parameters["activation_window"] = SourceActivationWindow(
                start_date=WINDOWS[s.source_id][0], end_date=WINDOWS[s.source_id][1]
            ).model_dump(mode="json")
            properties["activation_window"] = {
                "type": "object",
                "required": ["start_date", "end_date", "timezone"],
                "additionalProperties": False,
                "properties": {
                    k: {"type": "string"} for k in ("start_date", "end_date", "timezone")
                },
            }
        result.append(
            SourceDefinition(
                source_id=s.source_id,
                display_name=s.name,
                adapter_ref="builtin:technology_public@1",
                kind=SourceKind.API if s.source_id == "dart_skbp" else SourceKind.CRAWLER,
                acquisition_mode=s.mode,
                content_language=None if s.source_id == "bhvn_partner_news" else s.language,
                entry_url=s.urls[0],
                scheduler_group="technology." + s.domain,
                scheduler_constraints=SchedulerConstraints(
                    max_concurrency=2, minimum_request_gap_seconds=0.5
                ),
                default_polling_config=PollingConfig(target_interval_seconds=20),
                default_parameters=parameters,
                parameter_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": properties,
                },
                search_policy=SearchPolicy(mode="or")
                if s.mode is AcquisitionMode.BY_SEARCH
                else None,
                distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True)
                if s.mode.shared_distribution
                else None,
            )
        )
    return result


def listing_recipes():
    from .public_listing import Listing

    recipes = {}
    for s in CATALOG:
        values = []
        for i, u in enumerate(s.urls):
            parser = s.parser
            method = "GET"
            url = u
            if s.source_id == "fda_release":
                parser = ("bio_fda_approvals", "bio_fda_biologics", "bio_fda_calendar", "bio_fda_safety", "hims_fda_risk", "hims_fda_press", "hims_fda_policy", "nh_fda_oncology", "nh_fda_cdrh", "bio_fda_recalls")[i]
                url = FDA_CALENDAR if i == 2 else u
                if i == 9:
                    url = RECALL_API
                # The two public Drupal pages now stall on POST. GET with a
                # cadence bucket keeps the same entry coverage and fresh checks.
                # CDRH GET replicas were observed missing a real Dec-7 notice;
                # repeated read-only POSTs return the current official page.
                method = "POST" if i == 8 else "GET"
            elif s.source_id == "fiercebiotech_biotech":
                if i == 0:
                    url = "https://www.fiercebiotech.com/api/v1/fronts/51691?page=1&noHeroArticles=true"
                elif i == 1:
                    url,parser = "https://www.fiercehealthcare.com/api/v1/fronts/3986?page=1&noHeroArticles=false", "hims_fierce"
                else:
                    host,front = ("fiercebiotech.com","51701") if i == 2 else ("fiercehealthcare.com","3991")
                    url,parser = "https://www."+host+"/api/v1/fronts/"+front+"?page=1&noHeroArticles=false", "nh_fierce"
            elif s.source_id == "ema_chmp_highlights":
                method = "POST"
            elif s.source_id == "euronext_pharming":
                method = "POST"
            elif s.source_id in {
                "endpoints_biopharma",
                "stat_biotech_trials",
                "taiho_press_releases",
                "akeso_press_releases",
            }:
                method = "POST" if "prnewswire.com" not in u else "GET"
            elif s.source_id in {"hkex_akeso", "ash_cullinan"}:
                method = "POST"
            values.append(
                Listing(
                    u,
                    url,
                    parser,
                    s.route,
                    s.transport,
                    method=method,
                    fresh_query=s.source_id == 'fda_release' and i in {0,1,3},
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        recipes[s.source_id] = tuple(values)
    return recipes


def subscription_ids(sources, ticker):
    """The user's five-ticker portfolio, also respected by default materialization."""
    import json
    from pathlib import Path

    from .biopharma_sixth import TICKERS as SIXTH_TICKERS, subscription_ids as sixth_ids
    if ticker in SIXTH_TICKERS:
        return sixth_ids(sources, ticker)

    from .biopharma_fifth import TICKERS as FIFTH_TICKERS, subscription_ids as fifth_ids
    if ticker in FIFTH_TICKERS:
        return fifth_ids(sources, ticker)
    from .biopharma_disclosures import TICKERS as DISCLOSURE_TICKERS, subscription_ids as disclosure_ids
    if ticker in DISCLOSURE_TICKERS:
        return disclosure_ids(sources, ticker)
    if ticker in {"AUR", "APLD"}:
        from .mobility_datacenter_sources import subscription_ids as md_subscriptions
        return md_subscriptions(sources, ticker)
    if ticker in {"LEU","TEM","NTRA"}:
        from .nuclear_health_sources import subscription_ids as nh_subscriptions
        return nh_subscriptions(sources,ticker)
    if ticker == "FLY":
        from .fly_sources import subscription_ids as fly_subscriptions
        return fly_subscriptions(sources, ticker)
    if ticker == "HIMS":
        from .hims_sources import subscription_ids as hims_subscriptions
        return hims_subscriptions(sources,ticker)
    if ticker not in (*TICKERS, *EXPANSION_TICKERS):
        return None
    metadata = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf-8")
    )["sources"]
    approved = {s.source_id for s in CATALOG if ticker in s.tickers}
    if ticker in EXPANSION_TICKERS:
        approved = {"corporate_ir_press_releases", "endpoints_biopharma", "fda_release",
                    "fiercebiotech_biotech", "stat_biotech_trials"}
        excluded = {"investing_ticker_news", "investorshub_ticker_news",
                    "reuters_site_search", "yahoo_finance_news"}
        if ticker not in {"GPCR", "KOD"}:
            excluded.add("barrons_ticker_news")
        approved.update(source.source_id for source in sources
                        if source.enabled and source.delivery_mode == "production"
                        and metadata.get(source.source_id, {}).get("applicability") == "GLOBAL"
                        and source.source_id not in excluded
                        and (source.source_id != "newswire_rss" or source.default_parameters.get("rss_urls")))
        return approved
    for source in sources:
        entry = metadata.get(source.source_id, {})
        if not source.enabled or entry.get("applicability") != "GLOBAL":
            continue
        if source.source_id == "newswire_rss" and not source.default_parameters.get("rss_urls"):
            continue
        methods = {
            m
            for stage in ("listing", "body")
            for path in ("primary", "fallback")
            for m in entry.get(stage, {}).get(path, [])
        }
        chrome = any("CHROME" in m or "PLAYWRIGHT" in m for m in methods)
        if source.source_id == "yahoo_finance_news":
            continue
        if chrome and not (
            source.source_id == "reuters_site_search" and ticker in {"RGNX", "SMMT"}
        ):
            continue
        approved.add(source.source_id)
    return approved
