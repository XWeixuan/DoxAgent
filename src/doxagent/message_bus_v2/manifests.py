"""Initial source registry and default monitoring profile."""

from __future__ import annotations

from doxagent.message_bus_v2.corporate_ir.catalog import initial_source as initial_ir_source
from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
from doxagent.message_bus_v2.schema import (
    AcquisitionMode,
    ContentEnrichmentMode,
    DefaultMonitoringProfile,
    DefaultProfileEntry,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SearchPolicy,
    SourceDefinition,
    SourceKind,
    StreamingConfig,
    UpdateActor,
)


def _source(
    source_id: str,
    display_name: str,
    *,
    kind: SourceKind = SourceKind.API,
    scheduler_group: str | None = None,
    properties: dict[str, object] | None = None,
    default_parameters: dict[str, object] | None = None,
    required: list[str] | None = None,
    content_enrichment_mode: ContentEnrichmentMode = ContentEnrichmentMode.ENRICH,
    minimum_request_gap_seconds: int = 1,
    default_polling: PollingConfig | None = None,
    acquisition_mode: AcquisitionMode = AcquisitionMode.BY_TICKER,
    content_language: str | None = None,
    entry_url: str | None = None,
    site_id: str | None = None,
    enabled: bool = True,
    adapter_ref: str | None = None,
    search_policy: SearchPolicy | None = None,
    distribution_policy: DistributionPolicy | None = None,
) -> SourceDefinition:
    if acquisition_mode is AcquisitionMode.BY_DISTRIBUTION and kind is not SourceKind.CRAWLER:
        from .industry_sources import FEED_HTTP_EGRESSES

        properties = {
            **(properties or {}),
            "feed_http_routes": {
                "type": "array",
                "minItems": 1,
                "maxItems": 2,
                "items": {"type": "string", "enum": list(FEED_HTTP_EGRESSES)},
            },
        }
    return SourceDefinition(
        source_id=source_id,
        display_name=display_name,
        kind=kind,
        adapter_ref=adapter_ref or f"builtin:{source_id}",
        acquisition_mode=acquisition_mode,
        content_language=content_language,
        entry_url=entry_url,
        site_id=site_id,
        enabled=enabled,
        search_policy=search_policy,
        distribution_policy=distribution_policy,
        parameter_schema={
            "type": "object",
            "properties": {**(properties or {}), **({"http_listing_verified": {"type":"boolean"}} if source_id in {"investorshub_ticker_news","investing_ticker_news"} else {})},
            "required": required or [],
            "additionalProperties": False,
        },
        default_parameters=default_parameters or {},
        scheduler_group=scheduler_group or source_id,
        scheduler_constraints=SchedulerConstraints(
            minimum_request_gap_seconds=0 if source_id.endswith("_rss") or source_id in {
                "yahoo_finance_news", "investorshub_ticker_news", "investing_ticker_news",
                "barrons_ticker_news",
            } else minimum_request_gap_seconds,
            max_concurrency=8 if source_id in {"yahoo_finance_news","investorshub_ticker_news","investing_ticker_news","barrons_ticker_news"} else 4 if source_id.endswith("_rss") else 2 if source_id=='finnhub_company_news' else 1,
            capacity_mode="adaptive" if source_id.endswith("_rss") or source_id in {"finnhub_company_news","yahoo_finance_news","investorshub_ticker_news","investing_ticker_news","barrons_ticker_news"} else "fixed",
        ),
        default_polling_config=default_polling or PollingConfig(),
        content_enrichment_mode=content_enrichment_mode,
        updated_by=UpdateActor.SYSTEM,
        updated_reason="initial Message Bus v2 manifest",
    )


def initial_sources() -> list[SourceDefinition]:
    from .index_changes import initial_source as index_changes_source
    from .defense_sources import initial_sources as defense_sources
    from .sec_edgar import initial_source as initial_sec_source
    from .sec_edgar.latest import initial_source as initial_latest_sec_source
    from .technology_sources import initial_sources as technology_sources
    from .energy_catalog import initial_sources as energy_sources
    from .fintech_sources import initial_sources as fintech_sources
    from .biopharma_sources import initial_sources as biopharma_sources
    from .securities_sources import initial_sources as securities_sources
    from .materials_sources import initial_sources as materials_sources
    from .quantum_sources import initial_sources as quantum_sources
    from .aviation_sources import initial_sources as aviation_sources
    from .mobility_datacenter_sources import initial_sources as md_sources
    from .nuclear_health_sources import initial_sources as nh_sources
    from .fly_sources import initial_sources as fly_sources
    from .hims_sources import initial_sources as hims_sources
    from .space_sources import initial_sources as space_sources
    from .thefly_source import initial_source as initial_fly_source
    from .newswire_sources import initial_sources as massive_sources
    from .premium_publishers import initial_sources as premium_sources

    string_array = {"type": "array", "items": {"type": "string", "minLength": 1}}
    ticker_locator = {
        "listing_url": {"type": "string", "minLength": 1},
        "ticker_pages": {"type": "object", "additionalProperties": {"type": "string"}},
        "exchange": {"type": "string", "enum": ["NASDAQ", "NYSE", "AMEX"]},
    }
    from .press_streams import initial_sources as press_sources
    from .x_official import initial_source as x_source
    from .polling_cadence import RETIRED_SOURCES, source_defaults
    sources = [
        index_changes_source(),
        x_source(),
        *press_sources(),
        initial_sec_source(),
        initial_latest_sec_source(),
        *defense_sources(),
        *technology_sources(),
        *energy_sources(),
        *fintech_sources(),
        *biopharma_sources(),
        *securities_sources(),
        *materials_sources(),
        *quantum_sources(),
        *aviation_sources(),
        *space_sources(),
        *hims_sources(),
        *fly_sources(),
        *nh_sources(),
        *md_sources(),
        initial_fly_source(),
        initial_ir_source(),
        _source(
            "benzinga_news",
            "Benzinga News API",
            properties={"search_terms": {**string_array, "maxItems": 3}},
        ),
        _source("finnhub_company_news", "Finnhub Company News API"),
        _source(
            "stocktwits_messages",
            "Stocktwits Messages API",
            content_enrichment_mode=ContentEnrichmentMode.SKIP,
        ),
        _source(
            "tikhub_x_search",
            "TikHub X Search API",
            enabled=False,
            scheduler_group="tikhub",
            properties={"search_terms": {**string_array, "minItems": 1, "maxItems": 3}},
            required=["search_terms"],
            content_enrichment_mode=ContentEnrichmentMode.SKIP,
        ),
        _source(
            "tikhub_x_user_posts",
            "TikHub X User Posts API",
            enabled=False,
            scheduler_group="tikhub",
            properties={"usernames": {**string_array, "minItems": 1, "maxItems": 2}},
            required=["usernames"],
            content_enrichment_mode=ContentEnrichmentMode.SKIP,
        ),
        _source(
            "newswire_rss",
            "Newswire RSS",
            properties={
                "rss_urls": {**string_array, "minItems": 1, "maxItems": 3},
                "http_routes": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 2,
                    "items": {"type": "string", "enum": list(HTTP_EGRESSES)},
                },
            },
            required=["rss_urls"],
        ),
        _source(
            "yahoo_finance_news",
            "Yahoo Finance News",
            default_polling=PollingConfig(target_interval_seconds=30),
            properties={
                "snippet_count": {"type": "integer", "minimum": 10, "maximum": 200},
                "page_network_enabled": {"type": "boolean", "default": True},
            },
        ),
        _source("ibkr_news", "IBKR News API", scheduler_group="ibkr_news"),
        _source(
            "reuters_site_search",
            "Reuters Site Search",
            kind=SourceKind.CRAWLER,
            acquisition_mode=AcquisitionMode.BY_SEARCH,
            content_language="en",
            site_id="reuters",
            search_policy=SearchPolicy(mode="separate"),
            properties={
                "company_short_name": {"type": "string", "minLength": 1},
                "max_pages": {"type": "integer", "minimum": 1, "maximum": 10},
            },
        ),
        _source(
            "google_news_search_rss",
            "Google News Search RSS",
            acquisition_mode=AcquisitionMode.BY_SEARCH,
            content_language="en",
            search_policy=SearchPolicy(mode="or"),
            properties={
                "search_terms": {**string_array, "minItems": 1, "maxItems": 10},
                "domains": {**string_array, "maxItems": 10},
                "context_terms": {**string_array, "maxItems": 16},
                "require_relevance": {"type": "boolean", "default": True},
            },
            required=[],
            default_parameters={"require_relevance": True},
        ),
        _source(
            "ctee_semiconductor",
            "工商时报半导体栏目",
            kind=SourceKind.CRAWLER,
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="zh-Hant",
            entry_url="https://www.ctee.com.tw/industry/semi",
            site_id="ctee",
            enabled=False,
            distribution_policy=DistributionPolicy(jev_enabled=True),
            properties={"max_pages": {"type": "integer", "minimum": 1, "maximum": 20}},
            default_parameters={"max_pages": 8},
            default_polling=PollingConfig(target_interval_seconds=60),
            minimum_request_gap_seconds=3,
        ),
        _source(
            "barrons_ticker_news",
            "Barron's ticker news, Other Dow Jones and Press Releases (excluding IBD)",
            kind=SourceKind.CRAWLER,
            content_language="en",
            site_id="barrons",
            entry_url="https://www.barrons.com/market-data/stocks/{ticker}",
            adapter_ref="site:auto",
            default_polling=PollingConfig(target_interval_seconds=60),
            minimum_request_gap_seconds=5,
        ),
        _source(
            "trendforce_news",
            "TrendForce News",
            kind=SourceKind.CRAWLER,
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            entry_url="https://www.trendforce.com/news/",
            site_id="trendforce",
            adapter_ref="site:auto",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            properties={"max_pages": {"type": "integer", "minimum": 1, "maximum": 8}},
            default_parameters={"max_pages": 5},
            default_polling=PollingConfig(target_interval_seconds=60),
            minimum_request_gap_seconds=3,
        ),
        _source(
            "trendforce_press_releases",
            "TrendForce Press Releases",
            kind=SourceKind.CRAWLER,
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            entry_url="https://www.trendforce.com/presscenter/news",
            site_id="trendforce",
            adapter_ref="site:auto",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            properties={"max_pages": {"type": "integer", "minimum": 1, "maximum": 8}},
            default_parameters={"max_pages": 5},
            default_polling=PollingConfig(target_interval_seconds=60),
            minimum_request_gap_seconds=3,
            scheduler_group="trendforce_news",
        ),
        _source(
            "digitimes_semiconductors",
            "DIGITIMES Semiconductors More News",
            kind=SourceKind.CRAWLER,
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            entry_url="https://www.digitimes.com/topic/semiconductors/",
            site_id="digitimes",
            adapter_ref="site:auto",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            default_polling=PollingConfig(target_interval_seconds=60),
            minimum_request_gap_seconds=5,
        ),
        _source(
            "huggingnews_rss",
            "HuggingNews Atom",
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            entry_url="https://huggingnews.com/feed.xml",
            site_id="huggingnews",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            properties={"feed_proxy_url": {"type": "string", "minLength": 1}},
            default_parameters={"feed_proxy_url": "http://doxagent-egress-clash:18083"},
            default_polling=PollingConfig(target_interval_seconds=60),
            minimum_request_gap_seconds=3,
        ),
        _source(
            "tomshardware_rss",
            "Tom's Hardware RSS",
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            entry_url="https://www.tomshardware.com/feeds.xml",
            site_id="tomshardware",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            default_polling=PollingConfig(target_interval_seconds=60),
        ),
        _source(
            "thelec_semiconductors_rss",
            "The Elec Semiconductor RSS",
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="ko",
            entry_url="https://www.thelec.kr/rss/S1N2.xml",
            site_id="thelec",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            default_polling=PollingConfig(target_interval_seconds=60),
        ),
        _source(
            "etnews_rss",
            "ETNews RSS",
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="ko",
            entry_url="https://rss.etnews.com/06.xml",
            site_id="etnews",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            default_polling=PollingConfig(target_interval_seconds=60),
        ),
        _source(
            "digitimes_tw_rss",
            "DIGITIMES Taiwan RSS",
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="zh-Hant",
            entry_url="https://www.digitimes.com.tw/tech/rss/xml/xmlrss_10_40.xml",
            site_id="digitimes_tw",
            distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True),
            properties={"feed_proxy_url": {"type": "string", "minLength": 1}},
            default_parameters={"feed_http_routes": ["direct"]},
            default_polling=PollingConfig(target_interval_seconds=60),
        ),
        _source(
            "investorshub_ticker_news",
            "InvestorsHub ticker news",
            kind=SourceKind.CRAWLER,
            content_language="en",
            site_id="investorshub",
            entry_url="https://investorshub.advfn.com/stock-market/NASDAQ/{ticker}/news",
            adapter_ref="site:auto",
            properties=ticker_locator,
            default_parameters={
                "ticker_pages": {
                    ticker: f"https://investorshub.advfn.com/stock-market/{market}/{ticker}/news"
                    for ticker, market in [
                        ("MU", "NASDAQ"),
                        ("INTC", "NASDAQ"),
                        ("BE", "NYSE"),
                        ("RKLB", "NASDAQ"),
                        ("NBIS", "NASDAQ"),
                        ("COHR", "NYSE"),
                        ("ONDS", "NASDAQ"),
                        ("CEG", "NASDAQ"),
                        ("SNOW", "NYSE"),
                        ("IONQ", "NYSE"),
                    ]
                }
            },
            minimum_request_gap_seconds=3,
        ),
        _source(
            "investing_ticker_news",
            "Investing.com ticker news",
            kind=SourceKind.CRAWLER,
            content_language="en",
            site_id="investing",
            entry_url="https://www.investing.com/equities/",
            adapter_ref="site:auto",
            properties=ticker_locator,
            default_parameters={
                "ticker_pages": {
                    ticker: f"https://www.investing.com/equities/{slug}-news"
                    for ticker, slug in [
                        ("MU", "micron-tech"),
                        ("INTC", "intel-corp"),
                        ("BE", "bloom-energy-corp"),
                        ("RKLB", "vector-acquisition"),
                        ("NBIS", "yandex-nv"),
                        ("COHR", "coherent"),
                        ("ONDS", "ondas"),
                        ("CEG", "constellation-energy"),
                        ("SNOW", "snowflake-inc"),
                        ("IONQ", "dmy-technology-group-iii"),
                    ]
                }
            },
            minimum_request_gap_seconds=3,
        ),
        _source(
            "globenewswire_semiconductors_rss",
            "GlobeNewswire Semiconductors RSS",
            properties={"feed_browser_fallback": {"type": "boolean"}},
            default_parameters={"feed_browser_fallback": True},
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            site_id="globenewswire",
            entry_url="https://www.globenewswire.com/RssFeed/industry/9576-Semiconductors/feedTitle/GlobeNewswire%20-%20Industry%20News%20on%20Semiconductors",
            distribution_policy=DistributionPolicy(jev_enabled=True),
            minimum_request_gap_seconds=0,
        ),
        *massive_sources(),
        *premium_sources(),
    ]

    return [source_defaults(source) for source in sources if source.source_id not in RETIRED_SOURCES]


def initial_default_profile() -> DefaultMonitoringProfile:
    polling = PollingConfig(
        target_interval_seconds=60,
        tolerance_ratio=0.10,
        alert_after_seconds=1800,
        active_windows=[],
    )
    from .polling_cadence import SOURCE_INTERVALS
    profile = DefaultMonitoringProfile(
        profile_id="default",
        entries=[
            DefaultProfileEntry(
                source_id="benzinga_news",
                polling=polling,
                streaming=StreamingConfig(),
            ),
            DefaultProfileEntry(
                source_id="finnhub_company_news",
                polling=polling,
                streaming=StreamingConfig(),
            ),
            DefaultProfileEntry(
                source_id="yahoo_finance_news",
                polling=polling,
                streaming=StreamingConfig(),
            ),
            DefaultProfileEntry(
                source_id="ibkr_news",
                polling=polling,
                streaming=StreamingConfig(),
            ),
            DefaultProfileEntry(
                source_id="reuters_site_search",
                polling=polling,
                streaming=StreamingConfig(),
            ),
            DefaultProfileEntry(
                source_id="barrons_ticker_news",
                polling=PollingConfig(target_interval_seconds=60),
                streaming=StreamingConfig(),
            ),
            *[
                DefaultProfileEntry(
                    source_id=source_id, polling=polling, streaming=StreamingConfig()
                )
                for source_id in [
                    "investorshub_ticker_news",
                    "investing_ticker_news",
                ]
            ],
            DefaultProfileEntry(
                source_id="sec_edgar",
                polling=PollingConfig(target_interval_seconds=30),
                streaming=StreamingConfig(),
            ),
            DefaultProfileEntry(
                source_id="sec_latest_filings",
                polling=PollingConfig(target_interval_seconds=1),
                streaming=StreamingConfig(),
            ),
        ],
        updated_by=UpdateActor.SYSTEM,
        updated_reason=(
            "initial profile: Benzinga, Finnhub, Yahoo, IBKR, Reuters, Barron's, "
            "InvestorsHub, Investing.com and SEC EDGAR; "
            "shared calendar owns "
            "continuous-session "
            "polling and the 02:00 ET closed-day sweep"
        ),
    )

    return profile.model_copy(update={"entries": [entry.model_copy(update={"polling": entry.polling.model_copy(
        update={"target_interval_seconds": SOURCE_INTERVALS.get(entry.source_id, entry.polling.target_interval_seconds)})})
        for entry in profile.entries]})


__all__ = ["initial_default_profile", "initial_sources"]
