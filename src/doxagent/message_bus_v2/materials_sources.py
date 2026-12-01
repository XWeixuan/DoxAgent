"""Strategic materials publishers on the existing publisher HTTP lanes."""

from dataclasses import dataclass
from urllib.parse import urlencode

from .technology_sources import TechnologySource
from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)

TICKERS = ("USAR", "UAMY", "ALM")
SMM_API = "https://platform.metal.com/newscenter/new_en"
SP_TOKEN = "https://www.spglobal.com/content/spglobal/api/servlets/searchAuthToken.generate.json?division=energy"
SP_BROWSER = "https://www.spglobal.com/energy/en/news-research/latest-news#q=&rows=20&pagenum=1&sort=es_unified_dt%20desc&facets={%22es_theme_ss%22:[%22Metals%20%26%20Mining%22]}"
SP_QUERY = "https://www.spglobal.com/api/apps/spglobal-prod/query/spglobal-prod?" + urlencode(
    [
        ("q", "*:*"),
        ("rows", "40"),
        ("sort", "es_unified_dt desc"),
        ("fq", 'es_division_s:"S&P Global Energy"'),
        ("fq", 'es_content_type_s:("News" OR "Infographic")'),
        ("fq", 'es_theme_ss:"Metals & Mining"'),
        ("fq", 'es_language_s:"en"'),
    ]
)


@dataclass(frozen=True)
class MaterialsSource(TechnologySource):
    mode: AcquisitionMode = AcquisitionMode.BY_DISTRIBUTION


CATALOG = (
    MaterialsSource(
        "mofcom_announcements",
        "中国商务部 / 年度公告",
        "mofcom.gov.cn",
        ("https://www.mofcom.gov.cn/zcfb/blgg/gg/2026/index.html",),
        TICKERS,
        language="zh-CN",
        # User approved a fixed direct route on 2026-12-01 after proxy TLS failures.
        route="server-direct",
        parser="materials_mofcom",
        mode=AcquisitionMode.BY_TICKER,
    ),
    MaterialsSource(
        "dod_materials_releases_contracts",
        "Department of War / Releases & Contracts",
        "war.gov",
        ("https://www.war.gov/News/Releases/", "https://www.war.gov/News/Contracts/"),
        TICKERS,
        parser="materials_dod",
    ),
    MaterialsSource(
        "doe_critical_minerals",
        "DOE / Critical Minerals & Energy Innovation",
        "energy.gov",
        ("https://www.energy.gov/collection/view?paragraph=838379",),
        TICKERS,
        parser="materials_doe",
        mode=AcquisitionMode.BY_TICKER,
    ),
    MaterialsSource(
        "whitehouse_presidential_actions",
        "White House / Presidential Actions",
        "whitehouse.gov",
        ("https://www.whitehouse.gov/presidential-actions/",),
        TICKERS,
        parser="materials_whitehouse",
    ),
    MaterialsSource(
        "exim_news",
        "EXIM / News",
        "exim.gov",
        ("https://www.exim.gov/news",),
        TICKERS,
        parser="materials_exim",
    ),
    MaterialsSource(
        "smm_critical_materials",
        "SMM / Rare Earth, Antimony & Tungsten",
        "metal.com",
        (
            "https://news.metal.com/rare-earth",
            "https://news.metal.com/minor-metals/antimony",
            "https://news.metal.com/minor-metals/tungsten",
        ),
        TICKERS,
        parser="materials_smm",
    ),
    MaterialsSource(
        "spglobal_metals_mining",
        "S&P Global Energy / Metals & Mining",
        "spglobal.com",
        ("https://www.spglobal.com/energy/en/news-research/latest-news",),
        TICKERS,
        parser="materials_spglobal",
    ),
    MaterialsSource(
        "mining_critical_minerals",
        "MINING.COM / Critical Minerals",
        "mining.com",
        (
            "https://www.mining.com/category/critical-minerals/",
            "https://www.mining.com/category/critical-minerals/feed/",
        ),
        TICKERS,
        parser="materials_mining",
    ),
    MaterialsSource(
        "dla_strategic_materials",
        "DLA / Strategic Materials (UAMY)",
        "dla.mil",
        ("https://www.dla.mil/Strategic-Materials/Announcements/",),
        ("UAMY",),
        route="us-standard-5",
        parser="materials_dla",
        mode=AcquisitionMode.BY_TICKER,
    ),
)
SOURCES = {s.source_id: s for s in CATALOG}


def initial_sources():
    return [
        SourceDefinition(
            source_id=s.source_id,
            display_name=s.name,
            kind=SourceKind.CRAWLER,
            adapter_ref="builtin:technology_public@1",
            acquisition_mode=s.mode,
            content_language=s.language,
            entry_url=s.urls[0],
            scheduler_group="technology." + s.domain,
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
            distribution_policy=DistributionPolicy(
                jev_enabled=s.mode.shared_distribution, require_complete_body=True
            ),
        )
        for s in CATALOG
    ]


def listing_recipes():
    from .public_listing import Listing

    result = {}
    for s in CATALOG:
        entries = []
        for index, feed in enumerate(s.urls):
            url, method = feed, "GET"
            if s.source_id in {"doe_critical_minerals", "exim_news"}:
                method = "POST"
            if s.source_id == "smm_critical_materials":
                url = (
                    SMM_API
                    + "/get/news_list?"
                    + urlencode(
                        {
                            "page": 1,
                            "limit": 40,
                            "language": "en",
                            "news_metal": (30, 323, 324)[index],
                        }
                    )
                )
            elif s.source_id == "spglobal_metals_mining":
                url = SP_QUERY
            elif s.source_id == "mining_critical_minerals":
                url = "https://www.mining.com/wp-json/wp/v2/posts?" + urlencode(
                    {
                        "categories": 193542,
                        "per_page": 40,
                        "orderby": "date",
                        "order": "desc",
                        "_fields": "id,date_gmt,modified_gmt,link,title,excerpt,categories",
                    }
                )
                if index == 1:
                    url = feed
            parser = (
                "materials_mining_rss"
                if s.source_id == "mining_critical_minerals" and index == 1
                else s.parser
            )
            entries.append(
                Listing(
                    feed,
                    url,
                    parser,
                    route=s.route,
                    method=method,
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        result[s.source_id] = tuple(entries)
    return result


def subscription_ids(sources, ticker):
    if ticker not in TICKERS:
        return None
    import json
    from pathlib import Path

    catalog = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf-8")
    )["sources"]
    globals_ = {
        s.source_id
        for s in sources
        if s.enabled and s.delivery_mode != "test" and catalog.get(s.source_id, {}).get("applicability") == "GLOBAL"
    }
    if ticker == "UAMY":
        globals_.discard("reuters_site_search")
    return (
        globals_
        | {s.source_id for s in CATALOG if ticker in s.tickers}
        | ({"nist_news"} if ticker == "USAR" else set())
    )
