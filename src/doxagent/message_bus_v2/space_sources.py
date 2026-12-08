"""ASTS space publishers on the existing HTTP FEED scheduler and BODY pipeline."""

from dataclasses import replace
from urllib.parse import quote, urlencode, urlsplit

from .aviation_sources import AviationSource
from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)

FCC_HOME = "https://www.fcc.gov/"
ICFS = "https://fccprod.servicenowservices.com"
EU_PAGE = "https://www.consilium.europa.eu/en/press/press-releases/?topic=130653"
EU_RSS = "https://www.consilium.europa.eu/en/rss/pressreleases.ashx"
FCC_QUERIES = {
    "ASTS": {
        "edocs_queries": ["AST SpaceMobile", "AST & Science"],
        "ecfs_queries": ["docket:25-201", "filer:AST & Science"],
        "icfs_queries": ["callsign:S3065", "frn:0027863257"],
    },
    "RKLB": {
        "edocs_queries": ["Rocket Lab", "Iridium"],
        "ecfs_queries": ["docket:26-257", "filer:Rocket Lab"],
        "icfs_queries": ["company:Rocket Lab", "file:SAT-T/C-20260720-00302"],
    },
}

CATALOG = (
    AviationSource(
        "fcc_space_filings",
        "FCC / EDOCS, ECFS & ICFS",
        "fcc.gov",
        tuple(FCC_HOME + p for p in ("edocs", "ecfs", "icfs")),
        ("ASTS", "RKLB"),
        parser="space_fcc",
        route="us-standard-5",
        mode=AcquisitionMode.BY_TICKER,
        domains=("fcc.gov", "fccprod.servicenowservices.com"),
    ),
    AviationSource(
        "sda_news_releases",
        "SDA / News Releases",
        "sda.mil",
        ("https://www.sda.mil/home/news/news-releases/",),
        ("ASTS", "RKLB"),
        route="us-standard-5",
        parser="space_wp",
        mode=AcquisitionMode.BY_TICKER,
    ),
    AviationSource(
        "lightreading_satellite",
        "Light Reading / Satellite",
        "lightreading.com",
        ("https://www.lightreading.com/wireless/satellite",),
        ("ASTS",),
        parser="space_informa",
    ),
    AviationSource(
        "via_satellite",
        "Via Satellite / Connectivity, Launch & Government/Military",
        "satellitetoday.com",
        tuple(
            "https://www.satellitetoday.com/archives/" + p + "/"
            for p in ("connectivity", "launch", "government-military")
        ),
        ("ASTS", "RKLB"),
        route="us-standard-5",
        parser="space_wp",
    ),
    AviationSource(
        "att_news",
        "AT&T / News (ASTS)",
        "att.com",
        ("https://about.att.com/aboutus/newsarticle-search.html",),
        ("ASTS",),
        route="us-standard-5",
        parser="space_att",
    ),
    AviationSource(
        "blueorigin_news",
        "Blue Origin / News (ASTS)",
        "blueorigin.com",
        ("https://www.blueorigin.com/news",),
        ("ASTS",),
        route="us-standard-5",
        parser="space_blue",
    ),
    AviationSource(
        "asts_commercial_newsrooms",
        "ASTS Commercial Partners / Newsrooms (ASTS)",
        "satelliteconnecteurope.com",
        (
            "https://satelliteconnecteurope.com/news",
            "https://www.vodafone.com/news/newsroom",
            "https://corp.mobile.rakuten.co.jp/english/news/press/",
            "https://fireflyspace.com/news/",
            "https://www.verizon.com/about/news/press-releases",
        ),
        ("ASTS",),
        parser="space_partners",
        domains=(
            "satelliteconnecteurope.com",
            "vodafone.com",
            "rakuten.co.jp",
            "fireflyspace.com",
            "verizon.com",
        ),
    ),
    AviationSource(
        "eu_council_space",
        "EU Council / Space (ASTS)",
        "consilium.europa.eu",
        (EU_RSS,),
        ("ASTS",),
        route="de-standard-1",
        parser="rss",
        mode=AcquisitionMode.BY_TICKER,
    ),
    AviationSource(
        "fierce_network_d2d",
        "Fierce Network / Direct-to-Device (ASTS)",
        "fierce-network.com",
        ("https://www.fierce-network.com/keyword/direct-divice-d2d",),
        ("ASTS",),
        parser="space_fierce",
    ),
    AviationSource(
        "advancedtv_asts",
        "Advanced Television / AST SpaceMobile (ASTS)",
        "advanced-television.com",
        ("https://www.advanced-television.com/tag/ast-spacemobile/",),
        ("ASTS",),
        parser="space_wp",
    ),
    AviationSource(
        "telecoms_satellite",
        "Telecoms.com / Satellite (ASTS)",
        "telecoms.com",
        ("https://www.telecoms.com/telecoms-infrastructure/satellite",),
        ("ASTS",),
        route="us-standard-5",
        parser="space_informa",
    ),
    AviationSource(
        "spaceflightnow_asts",
        "Spaceflight Now / AST SpaceMobile & Firefly",
        "spaceflightnow.com",
        ("https://spaceflightnow.com/tag/ast-spacemobile/", "https://spaceflightnow.com/tag/firefly-aerospace/"),
        ("ASTS", "FLY"),
        parser="space_spaceflight",
    ),
)
SOURCES = {s.source_id: s for s in CATALOG}


def initial_sources():
    from .polling_cadence import RETIRED_SOURCES

    result = []
    for s in CATALOG:
        if s.source_id in RETIRED_SOURCES:
            continue
        props = {"discovery_mode": {"enum": ["http_listing"]}}
        params = {"discovery_mode": "http_listing"}
        if s.source_id == "fcc_space_filings":
            for entry in ("edocs", "ecfs", "icfs"):
                props[entry + "_queries"] = {
                    "type": "array",
                    "maxItems": 2,
                    "items": {"type": "string", "minLength": 1, "maxLength": 240},
                }
                params[entry + "_queries"] = []
        result.append(
            SourceDefinition(
                source_id=s.source_id,
                display_name=s.name,
                kind=SourceKind.CRAWLER,
                adapter_ref="builtin:technology_public@1",
                acquisition_mode=s.mode,
                content_language="en",
                entry_url=EU_PAGE if s.source_id == "eu_council_space" else s.urls[0],
                scheduler_group="technology." + s.domain,
                scheduler_constraints=SchedulerConstraints(
                    max_concurrency=2, minimum_request_gap_seconds=0.5
                ),
                default_polling_config=PollingConfig(target_interval_seconds=20),
                distribution_policy=DistributionPolicy(
                    jev_enabled=s.mode.shared_distribution, require_complete_body=True
                ),
                default_parameters=params,
                parameter_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "properties": props,
                },
            )
        )
    return result


def listing_recipes():
    from .public_listing import Listing

    result = {}
    fields = "id,date_gmt,modified_gmt,link,title,excerpt,categories,tags"
    for s in CATALOG:
        recipes = []
        for i, u in enumerate(s.urls):
            url, parser, method, route = u, s.parser, "GET", s.route
            if s.source_id == "sda_news_releases":
                url = "https://www.sda.mil/wp-json/wp/v2/posts?categories=114"
            elif s.source_id == "via_satellite":
                url = "https://www.satellitetoday.com/?rest_route=/wp/v2/posts&categories=" + str(
                    (4150, 3392, 1367)[i]
                )
            elif s.source_id == "advancedtv_asts":
                url = "https://www.advanced-television.com/wp-json/wp/v2/posts?tags=5899"
            elif s.source_id == "lightreading_satellite":
                url += ".data"
            elif s.source_id == "asts_commercial_newsrooms":
                parser = (
                    "space_sce",
                    "space_vodafone",
                    "space_rakuten",
                    "space_wp",
                    "space_verizon",
                )[i]
                if i == 1:
                    url += (
                        "?async=1&page=1&categories=*&tags=*&year=*"
                        "&sortorder=desc&search=*&freetext=*"
                    )
                elif i == 2:
                    route = "jp-standard-6"
                elif i == 3:
                    url = "https://fireflyspace.com/wp-json/wp/v2/posts?"
            elif s.source_id == "eu_council_space":
                url, parser = EU_PAGE, "space_council"
            elif s.source_id == "fierce_network_d2d":
                url = (
                    "https://www.fierce-network.com/jsonapi/node/article"
                    "?filter[field_keywords.id]=26396604-3b83-49e7-a4e3-de17dcf6a9ec"
                    "&sort=-field_date_published&page[limit]=30"
                    "&fields[node--article]=title,path,field_date_published,changed,drupal_internal__nid"
                )
            if parser == "space_wp":
                url += (
                    ("" if url.endswith("?") else "&")
                    + "per_page=30&orderby=date&order=desc&_fields="
                    + fields
                )
            recipes.append(
                Listing(
                    u,
                    url,
                    parser,
                    route=route,
                    method=method,
                    rss_fallback=s.source_id == "eu_council_space",
                    cache_diagnostic_only=True,
                )
            )
        result[s.source_id] = tuple(recipes)
    return result


def endpoint_recipes(source, binding):
    """Every FCC query is an independent scheduler unit, with an enforced two-query cap."""
    from .public_listing import Listing

    if binding is None:
        raise ValueError("fcc_requires_ticker_query_configuration")
    result = []
    for entry in ("edocs", "ecfs", "icfs"):
        queries = binding.source_parameters.get(entry + "_queries", [])
        if not isinstance(queries, list) or len(queries) > 2:
            raise ValueError("fcc_" + entry + "_queries_maximum_2")
        for query in queries:
            if not isinstance(query, str) or not query.strip():
                raise ValueError("fcc_query_must_not_be_empty")
            if entry == "ecfs":
                field, sep, value = query.partition(":")
                if not sep or field not in {"docket", "filer"}:
                    raise ValueError("fcc_ecfs_query_requires_docket_or_filer_prefix")
                params = {
                    "proceedings.name" if field == "docket" else "filers.name": value,
                    "limit": 100,
                    "offset": 0,
                    "sort": "date_disseminated,DESC",
                }
                url = "https://ecfsapi.fcc.gov/filings?" + urlencode(params)
            elif entry == "icfs":
                url = ICFS + "/api/now/sp/widget/343441971bb5ed50cc135247624bcb9b"
            else:
                url = FCC_HOME + "edocs/search-results?" + urlencode(
                    {"t": "quick", "search": query}, quote_via=quote
                )
            result.append(
                Listing(
                    FCC_HOME + entry + "#" + urlencode({"query": query}),
                    url,
                    "space_fcc_" + entry,
                    route="sg-standard-1" if entry == "edocs" else "us-standard-5",
                    method="POST" if entry == "icfs" else "GET",
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
    if not result:
        raise ValueError("fcc_requires_at_least_one_query")
    return tuple(result)


def body_spec(spec, url):
    if not spec.accepts(url):
        raise ValueError("space_article_host_not_approved")
    host = urlsplit(url).hostname.removeprefix("www.")
    route = "jp-standard-6" if host == "corp.mobile.rakuten.co.jp" else spec.route
    return replace(spec, domain=host, route=route)


ASTS_INDUSTRY = {s.source_id for s in CATALOG} | {
    "nasaspaceflight_news", "ars_space",
    "corporate_ir_press_releases",
    "aviationweek_rocketlab",
    "aviationweek_rss",
    "spacecom_launches",
    "spacenews_rss",
    "airspaceforces_space",
    "breakingdefense_space",
    "defensescoop_space",
    "ssc_newsroom",
    "dod_contracts",
}
RKLB_ADDITIONS = {"fcc_space_filings", "sda_news_releases"}


def subscription_ids(sources, ticker):
    if ticker != "ASTS":
        return None
    import json
    from pathlib import Path

    metadata = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8")
    )["sources"]
    from .polling_cadence import RETIRED_SOURCES

    return (ASTS_INDUSTRY - RETIRED_SOURCES) | {
        s.source_id
        for s in sources
        if s.enabled
        and s.source_id not in RETIRED_SOURCES
        and s.delivery_mode == "production"
        and metadata.get(s.source_id, {}).get("applicability") == "GLOBAL"
        and (s.source_id != "newswire_rss" or s.default_parameters.get("rss_urls"))
    }
