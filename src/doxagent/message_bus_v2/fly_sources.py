"""Firefly publishers on existing shared HTTP FEED and BODY workers."""

import json
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .aviation_sources import AviationSource
from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)

NASA_RELEASES = "https://www.nasa.gov/news-release/"
NASA_CLPS = "https://www.nasa.gov/commercial-lunar-payload-services/clps-news/"
NASA_MOON = "https://www.nasa.gov/moonbase-media-resources/"
SSC_MEDIA = "https://www.ssc.spaceforce.mil/Connect-With-Us/Media-Room"
FAA_STATEMENTS = "https://www.faa.gov/newsroom/statements/general-statements"
FLY_IR = "https://investors.fireflyspace.com/news"
WP_FIELDS = "id,link,date_gmt,title,excerpt,content,modified_gmt"

CATALOG = (
    AviationSource(
        "nasaspaceflight_news",
        "NASASpaceflight / News",
        "nasaspaceflight.com",
        ("https://www.nasaspaceflight.com/",),
        ("FLY", "RKLB", "ASTS"),
        route="us-standard-5",
        parser="fly_nsf",
    ),
    AviationSource(
        "ars_space",
        "Ars Technica / Space",
        "arstechnica.com",
        ("https://arstechnica.com/space/",),
        ("FLY", "RKLB", "ASTS"),
        route="us-standard-5",
        parser="fly_ars",
    ),
    AviationSource(
        "fly_commercial_newsrooms",
        "FLY Commercial Customers / Synspective, Northrop & Lockheed (FLY)",
        "synspective.com",
        (
            "https://www.synspective.com/news/?c=1-1-&keyword&year",
            "https://news.northropgrumman.com/",
            "https://news.lockheedmartin.com/news-releases",
        ),
        ("FLY",),
        parser="fly_customers",
        domains=("synspective.com", "northropgrumman.com", "lockheedmartin.com"),
    ),
)
UPGRADES = (
    AviationSource(
        "nasa_2026_releases",
        "NASA / News Releases, CLPS & Moon Base",
        "nasa.gov",
        (NASA_RELEASES, NASA_CLPS, NASA_MOON),
        ("RKLB", "FLY"),
        parser="fly_nasa",
    ),
    AviationSource(
        "ssc_newsroom",
        "Space Systems Command / Newsroom & Media Room",
        "ssc.spaceforce.mil",
        ("https://www.ssc.spaceforce.mil/Newsroom", SSC_MEDIA),
        ("RKLB", "ASTS", "FLY"),
        route="us-standard-5",
        parser="fly_ssc",
    ),
)
SOURCES = {s.source_id: s for s in (*CATALOG, *UPGRADES)}


def definitions(specs):
    return [
        SourceDefinition(
            source_id=s.source_id,
            display_name=s.name,
            kind=SourceKind.CRAWLER,
            adapter_ref="builtin:technology_public@1",
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language="en",
            entry_url=s.urls[0],
            scheduler_group="technology." + s.domain,
            scheduler_constraints=SchedulerConstraints(
                max_concurrency=2, minimum_request_gap_seconds=0.5
            ),
            default_polling_config=PollingConfig(target_interval_seconds=20),
            distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True),
            default_parameters={"discovery_mode": "http_listing"},
            parameter_schema={
                "type": "object",
                "properties": {"discovery_mode": {"const": "http_listing"}},
                "additionalProperties": False,
            },
        )
        for s in specs
    ]


def initial_sources():
    return definitions(CATALOG)


def upgrade_definitions():
    return {s.source_id: s for s in definitions(UPGRADES)}


def listing_recipes():
    from .public_listing import Listing

    result = {}
    for spec in (*CATALOG, *UPGRADES):
        entries = []
        for i, feed in enumerate(spec.urls):
            url, parser, method, route = feed, spec.parser, "GET", spec.route
            if spec.source_id == "nasa_2026_releases":
                parser = ("fly_nasa_api", "fly_nasa_clps", "fly_nasa_moon")[i]
                if i == 0:
                    url = "https://www.nasa.gov/wp-json/wp/v2/press-release?" + urlencode(
                        {"per_page": 50, "orderby": "date", "order": "desc", "_fields": WP_FIELDS}
                    )
                elif i == 1:
                    # Exact content-list request used by the CLPS frontend pagination.
                    url = "https://www.nasa.gov/wp-json/nasa-hds/v1/content-lists?" + urlencode(
                        {
                            "postType": "post,feature,press-release",
                            "postId": "357418",
                            "maxPages": 27,
                            "perPage": 30,
                            "categories": "10574",
                            "newsTags": "",
                            "layout": "grid",
                            "showThumbnails": "no",
                            "showReadTime": "yes",
                            "showExcerpts": "yes",
                            "showContentTypeTags": "yes",
                            "pageClicked": 1,
                        }
                    )
            elif spec.source_id == "ssc_newsroom":
                parser = "fly_ssc_media" if i else "fly_ssc_news"
            elif spec.source_id == "fly_commercial_newsrooms":
                parser = ("fly_syn", "fly_northrop", "fly_lockheed")[i]
                route = "direct" if i == 1 else "us-standard-5"
                if i == 2:
                    method = "POST"  # Verified read-only newsroom list handler.
            elif spec.source_id == "nasaspaceflight_news":
                method = "POST"  # GET and POST item sets matched; GET has edge caching.
            entries.append(
                Listing(
                    feed,
                    url,
                    parser,
                    route=route,
                    method=method,
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        result[spec.source_id] = tuple(entries)
    return result


def body_spec(spec, url):
    if not spec.accepts(url):
        raise ValueError("fly_body_host_not_approved")
    host = urlsplit(url).hostname.removeprefix("www.")
    route = (
        ("direct" if host == "news.northropgrumman.com" else "us-standard-5")
        if spec.source_id == "fly_commercial_newsrooms"
        else spec.route
    )
    return replace(spec, domain=host, route=route)


ADDITIONS = {"nasaspaceflight_news", "ars_space"}
INDUSTRY = {s.source_id for s in (*CATALOG, *UPGRADES)} | {
    "corporate_ir_press_releases",
    "faa_press_releases",
    "aviationweek_rocketlab",
    "dod_contracts",
    "dod_releases",
    "spacenews_rss",
    "breakingdefense_space",
    "defensescoop_space",
    "airspaceforces_space",
    "spacecom_launches",
    "nro_press_releases",
    "sda_news_releases",
    "darpa_news",
    "spaceflightnow_asts",
}


def subscription_ids(sources, ticker):
    if ticker in {"ASTS", "RKLB"}:
        return ADDITIONS
    if ticker != "FLY":
        return None
    from .polling_cadence import RETIRED_SOURCES

    catalog = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8")
    )["sources"]
    return INDUSTRY | {
        s.source_id
        for s in sources
        if s.enabled
        and s.delivery_mode == "production"
        and s.source_id not in RETIRED_SOURCES
        and catalog.get(s.source_id, {}).get("applicability") == "GLOBAL"
    }
