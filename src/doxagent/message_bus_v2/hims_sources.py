"""HIMS additions share the existing low-cost source and FEED owners."""

import json
from dataclasses import replace
from pathlib import Path

from .aviation_sources import AviationSource
from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)

CATALOG = (
    AviationSource(
        "ftc_press_releases",
        "FTC / Press Releases",
        "ftc.gov",
        ("https://www.ftc.gov/news-events/news/press-releases",),
        ("HIMS",),
        parser="hims_ftc",
    ),
    AviationSource(
        "hims_related_press_releases",
        "HIMS Related Companies / Novo, Lilly & Ro (HIMS)",
        "novonordisk-us.com",
        (
            "https://www.novonordisk-us.com/media/press-releases.html",
            "https://investor.lilly.com/rss/news-releases.xml",
            "https://www.prnewswire.com/news/ro/",
        ),
        ("HIMS",),
        parser="hims_partners",
        domains=("novonordisk-us.com", "lilly.com", "ro.co", "prnewswire.com"),
    ),
    AviationSource(
        "hunterbrook_hims",
        "Hunterbrook / News (HIMS)",
        "hntrbrk.com",
        ("https://hntrbrk.com/",),
        ("HIMS",),
        parser="hims_hunter",
    ),
)
SOURCES = {s.source_id: s for s in CATALOG}
HIMS_Q4 = "https://investors.hims.com/feed/PressRelease.svc/GetPressReleaseList?LanguageId=1&bodyType=0&pressReleaseDateFilter=1&categoryId=00000000-0000-0000-0000-000000000000&year=-1&pageNumber=0&pageSize=30&includeTags=true"
HIMS_NEWS = "https://news.hims.com/"


def initial_sources():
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
            default_parameters={"discovery_mode": "http_listing"},
            parameter_schema={
                "type": "object",
                "properties": {"discovery_mode": {"const": "http_listing"}},
                "additionalProperties": False,
            },
            distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True),
        )
        for s in CATALOG
    ]


def listing_recipes():
    from .public_listing import Listing

    return {
        s.source_id: tuple(
            Listing(
                u,
                u,
                ("hims_novo", "rss", "hims_ro_wire")[i]
                if s.source_id == "hims_related_press_releases"
                else s.parser,
                route=("direct", "tr-standard-1", "de-standard-1")[i]
                if s.source_id == "hims_related_press_releases" else "direct",
                method="POST" if s.source_id == "ftc_press_releases" else "GET",
                rss_fallback=False,
                cache_diagnostic_only=True,
            )
            for i, u in enumerate(s.urls)
        )
        for s in CATALOG
    }


def body_spec(spec, url):
    if not spec.accepts(url):
        raise ValueError("hims_body_host_not_approved")
    from urllib.parse import urlsplit

    host = urlsplit(url).hostname.removeprefix("www.")
    route = spec.route
    if spec.source_id == "hims_related_press_releases":
        if host == "investor.lilly.com":
            route = "tr-standard-1"
        elif host == "prnewswire.com":
            route = "de-standard-1"
    return replace(spec, domain=host, route=route)


def subscription_ids(sources, ticker):
    if ticker != "HIMS":
        return None
    from .polling_cadence import RETIRED_SOURCES

    m = json.loads(Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8"))[
        "sources"
    ]
    return (
        {s.source_id for s in CATALOG}
        | {
            "fda_release",
            "stat_biotech_trials",
            "fiercebiotech_biotech",
            "endpoints_biopharma",
            "corporate_ir_press_releases",
        }
        | {
            s.source_id
            for s in sources
            if s.enabled
            and s.delivery_mode == "production"
            and s.source_id not in RETIRED_SOURCES
            and m.get(s.source_id, {}).get("applicability") == "GLOBAL"
        }
    )
