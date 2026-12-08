"""Transport and data-center publishers on the existing shared HTTP/BODY pipeline."""

import json
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from .aviation_sources import AviationSource
from .nuclear_health_sources import Q4_QUERY
from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)

FR_PAGE = "https://www.federalregister.gov/public-inspection/current"
FR_API = "https://www.federalregister.gov/api/v1/public-inspection-documents.json?" + urlencode(
    {
        "conditions[agencies][]": [
            "federal-motor-carrier-safety-administration",
            "national-highway-traffic-safety-administration",
            "transportation-department",
        ],
        "per_page": 100,
        "order": "newest",
    },
    doseq=True,
)
VOLVO_API = "https://www.volvoautonomoussolutions.com/content/volvo-autonomous-solutions/global/en-en/news-and-insights/jcr:content/root/responsivegrid/articlelist.model.1.json"
MAC_PAGE = "https://www.macquarie.com/us/en/about/company/macquarie-asset-management/news.html"
MAC_API = "https://www.macquarie.com/api/search?" + urlencode(
    {
        "c": "macq:press-releases",
        "size": 30,
        "currentUrl": urlsplit(MAC_PAGE).path,
        "co": "us",
        "la": "en",
        "t": "mac-common:region,mac-common:press-releases/year",
        "sort": "publishDateMillis",
        "order": "desc",
        "from": 0,
    }
)
WBRC_PAGE = "https://www.wbrc.com/news/investigate/data-center-projects/"
WBRC_API = "https://www.wbrc.com/pf/api/v3/content/fetch/site-service-content-feed?" + urlencode(
    {
        "query": json.dumps(
            {
                "uri": "/news/investigate/data-center-projects/",
                "section": "/news/investigate/data-center-projects",
                "feedSize": 50,
                "includedTypes": "article",
                "arc-site": "wbrc",
            },
            separators=(",", ":"),
        ),
        "_website": "wbrc",
    }
)

CATALOG = (
    AviationSource(
        "federal_register_transport",
        "Federal Register / Transportation Public Inspection",
        "federalregister.gov",
        (FR_PAGE,),
        ("AUR",),
        parser="md_fr",
    ),
    AviationSource(
        "freightwaves_news",
        "FreightWaves / News",
        "freightwaves.com",
        ("https://www.freightwaves.com/news/category/news",),
        ("AUR",),
        parser="md_wp",
    ),
    AviationSource(
        "techcrunch_transportation",
        "TechCrunch / Transportation",
        "techcrunch.com",
        ("https://techcrunch.com/category/transportation/",),
        ("AUR",),
        parser="md_wp",
    ),
    AviationSource(
        "trucking_dive",
        "Trucking Dive / News",
        "truckingdive.com",
        ("https://www.truckingdive.com/",),
        ("AUR",),
        parser="md_dive",
        transport="urllib",
    ),
    AviationSource(
        "transport_topics_autonomous",
        "Transport Topics / Autonomous",
        "ttnews.com",
        ("https://www.ttnews.com/autonomous",),
        ("AUR",),
        parser="md_tt",
        route="us-standard-5",
    ),
    AviationSource(
        "landline_news",
        "Land Line Media / News",
        "landline.media",
        ("https://landline.media/news/",),
        ("AUR",),
        parser="md_landline",
    ),
    AviationSource(
        "teamsters_driverless",
        "Teamsters / Driverless Cars & Trucks",
        "teamster.org",
        ("https://teamster.org/campaigns/ab-316/",),
        ("AUR",),
        parser="md_teamsters",
    ),
    AviationSource(
        "aur_partner_news",
        "AUR Partner News / Volvo, AUMOVIO & PACCAR (AUR)",
        "volvoautonomoussolutions.com",
        (
            "https://www.volvoautonomoussolutions.com/en-en/news-and-insights.html",
            "https://www.aumovio.com/en/company/press/press-releases.html",
            "https://investors.paccar.com/financial-news/default.aspx",
        ),
        ("AUR",),
        parser="md_partners",
        domains=("volvoautonomoussolutions.com", "aumovio.com", "paccar.com"),
    ),
    AviationSource(
        "aur_state_dmv",
        "State DMV / Texas & California (AUR)",
        "txdmv.blogs.govdelivery.com",
        (
            "https://txdmv.blogs.govdelivery.com/category/news-and-information/",
            "https://www.dmv.ca.gov/portal/news-and-media/news-releases/",
        ),
        ("AUR",),
        parser="md_dmv",
        mode=AcquisitionMode.BY_TICKER,
        domains=("txdmv.blogs.govdelivery.com", "dmv.ca.gov"),
    ),
    AviationSource(
        "ferc_news",
        "FERC / News Releases & Headlines",
        "ferc.gov",
        ("https://www.ferc.gov/news-events/news/news-releases-headlines",),
        ("APLD", "NBIS", "BE", "CEG"),
        parser="md_ferc",
        route="us-standard-5",
        mode=AcquisitionMode.BY_TICKER,
    ),
    AviationSource(
        "bisnow_datacenter",
        "Bisnow / Data Center",
        "bisnow.com",
        ("https://www.bisnow.com/news/data-center",),
        ("APLD", "NBIS", "BE", "CEG"),
        parser="md_bisnow",
    ),
    AviationSource(
        "apld_customer_news",
        "APLD Customer News / CoreWeave, B&W, MDU, Macquarie & Oracle (APLD)",
        "coreweave.com",
        (
            "https://investors.coreweave.com/news/default.aspx",
            "https://investors.babcock.com/home/press-releases",
            "https://investor.mdu.com/news/default.aspx",
            MAC_PAGE,
            "https://investor.oracle.com/investor-news/default.aspx",
        ),
        ("APLD",),
        parser="md_customers",
        domains=("coreweave.com", "babcock.com", "mdu.com", "macquarie.com", "oracle.com"),
    ),
    AviationSource(
        "apld_local_projects",
        "APLD Local Project News / North Dakota Monitor & WBRC (APLD)",
        "northdakotamonitor.com",
        ("https://northdakotamonitor.com/category/energy-environment/", WBRC_PAGE),
        ("APLD",),
        parser="md_local",
        domains=("northdakotamonitor.com", "wbrc.com"),
    ),
)
SOURCES = {s.source_id: s for s in CATALOG}


def initial_sources():
    return [
        SourceDefinition(
            source_id=s.source_id,
            display_name=s.name,
            kind=SourceKind.API
            if s.source_id == "federal_register_transport"
            else SourceKind.CRAWLER,
            adapter_ref="builtin:technology_public@1",
            acquisition_mode=s.mode,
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

    out = {}
    for s in CATALOG:
        entries = []
        for i, feed in enumerate(s.urls):
            url, parser, route = feed, s.parser, s.route
            if s.source_id == "federal_register_transport":
                url = FR_API
            elif s.source_id in {"freightwaves_news", "techcrunch_transportation"}:
                category = 11320 if s.source_id == "freightwaves_news" else 2401
                url = (
                    "https://www."
                    + s.domain
                    + "/wp-json/wp/v2/posts?categories="
                    + str(category)
                    + "&per_page=30&_fields=id,link,date_gmt,modified_gmt,title,excerpt,categories"
                )
            elif s.source_id == "aur_partner_news":
                parser = ("md_volvo", "md_aumovio", "md_q4")[i]
                if i == 0:
                    url = VOLVO_API
                elif i == 2:
                    url, route = (
                        "https://investors.paccar.com/feed/PressRelease.svc/GetPressReleaseList?"
                        + Q4_QUERY,
                        "us-standard-5",
                    )
            elif s.source_id == "aur_state_dmv":
                parser = ("md_tx", "md_ca")[i]
                route = "us-standard-5" if i == 0 else "direct"
            elif s.source_id == "apld_customer_news":
                parser = ("md_q4", "md_babcock", "md_q4", "md_macquarie", "md_q4")[i]
                if parser == "md_q4":
                    url, route = (
                        "https://"
                        + urlsplit(feed).hostname
                        + "/feed/PressRelease.svc/GetPressReleaseList?"
                        + Q4_QUERY,
                        "us-standard-5",
                    )
                elif i == 3:
                    url = MAC_API
            elif s.source_id == "apld_local_projects":
                parser = ("md_nd", "md_wbrc")[i]
                if i == 1:
                    url = WBRC_API
            entries.append(
                Listing(
                    feed,
                    url,
                    parser,
                    route=route,
                    transport=s.transport,
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        out[s.source_id] = tuple(entries)
    return out


def body_spec(spec, url):
    if not spec.accepts(url):
        raise ValueError("mobility_datacenter_body_host_not_approved")
    host = urlsplit(url).hostname.removeprefix("www.")
    route = (
        "us-standard-5"
        if host
        in {
            "investors.paccar.com",
            "investors.coreweave.com",
            "investor.mdu.com",
            "investor.oracle.com",
            "txdmv.blogs.govdelivery.com",
            "ferc.gov",
            "ttnews.com",
        }
        else spec.route
    )
    return replace(spec, domain=host, route=route)


def subscription_ids(sources, ticker):
    if ticker in {"NBIS", "BE", "CEG"}:
        return {"ferc_news", "bisnow_datacenter"}
    if ticker not in {"AUR", "APLD"}:
        return None
    from .polling_cadence import RETIRED_SOURCES

    meta = json.loads(Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8"))[
        "sources"
    ]
    result = {s.source_id for s in CATALOG if ticker in s.tickers} | {
        "corporate_ir_press_releases",
        "whitehouse_presidential_actions",
    }
    if ticker == "APLD":
        result |= {
            "dcd_infrastructure_rss",
            "data_center_frontier",
            "utility_dive",
            "power_magazine_energy",
            "power_engineering_energy",
            "canary_media",
            "crn_cloud_security_datacenter",
            "siliconangle_software",
            "doe_energy_news",
        }
    result |= {
        s.source_id
        for s in sources
        if s.enabled
        and s.delivery_mode == "production"
        and s.source_id not in RETIRED_SOURCES
        and meta.get(s.source_id, {}).get("applicability") == "GLOBAL"
    }
    if ticker == "AUR":
        result.discard("reuters_site_search")
    return result
