"""LEU/TEM/NTRA publishers reuse shared FEED discovery and normal BODY work."""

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

NNSA = "https://www.energy.gov/nnsa/listings/nnsa-news"
FDA_ONCOLOGY = "https://www.fda.gov/drugs/cancer-approvals/oncology-cancerhematologic-malignancies-approval-notifications"
FDA_CDRH = (
    "https://www.fda.gov/medical-devices/medical-devices-news-and-events/cdrh-new-news-and-updates"
)
CMS_REPORT = "https://www.cms.gov/medicare-coverage-database/reports/national-coverage-whats-new-report.aspx?docType=all&timeframe=30"
CMS_DATA = "https://www.cms.gov/medicare-coverage-database/json/national-coverage-whats-new-report.ashx?timeframe=30"
ROCHE_API = "https://api-prod.roche.com/externaldatasources/news"
Q4_QUERY = (
    "LanguageId=1&bodyType=0&pressReleaseDateFilter=1&"
    "categoryId=00000000-0000-0000-0000-000000000000&year=-1&pageNumber=0&pageSize=30&includeTags=true"
)
MRNA_API = "https://www.accessnewswire.com/qm/data/getHeadlines.json?" + urlencode(
    {
        "topics": "MRNA",
        "excludeTopics": "NONCOMPANY",
        "noSrc": "qmr",
        "src": "pzo,bayaw,prn,bwi,TheNewsWire,nfil,actw,irw,acn,cnw,nwd,glpr,nwmw",
        "limit": 50,
        "summary": "true",
        "thumbnailurl": "false",
        "summLen": 300,
    }
)
GENOME_QUERY = {
    "excludeSections": "/other-media, /video",
    "feature": "section-results-list",
    "feedOffset": 0,
    "feedSize": 30,
    "includeSections": "/news",
}
GENOME_API = "https://www.genomeweb.com/pf/api/v3/content/fetch/story-feed-sections?" + urlencode(
    {"query": json.dumps(GENOME_QUERY, separators=(",", ":")), "_website": "genome-web"}
)

CATALOG = (
    AviationSource(
        "nucnet_news",
        "NucNet / All News",
        "nucnet.org",
        ("https://www.nucnet.org/news",),
        ("LEU", "CEG"),
        parser="nh_nucnet",
    ),
    AviationSource(
        "yonhap_energy_resources",
        "Yonhap / Energy & Resources",
        "yna.co.kr",
        ("https://www.yna.co.kr/industry/energy-resource",),
        ("LEU",),
        language="ko",
        parser="nh_yonhap",
    ),
    AviationSource(
        "leu_nuclear_partners",
        "LEU Advanced Nuclear Customers & Peers (LEU)",
        "oklo.com",
        (
            "https://oklo.com/newsroom",
            "https://investors.x-energy.com/news",
            "https://www.radiantnuclear.com/news",
            "https://antaresindustries.com/updates",
            "https://khnp.co.kr/eng/selectBbsNttList.do?bbsNo=84&key=565",
        ),
        ("LEU",),
        parser="nh_nuclear_partners",
        domains=(
            "oklo.com",
            "x-energy.com",
            "radiantnuclear.com",
            "antaresindustries.com",
            "khnp.co.kr",
        ),
    ),
    AviationSource(
        "interfax_rosatom",
        "Interfax / Rosatom (LEU)",
        "interfax.ru",
        ("https://www.interfax.ru/tags/%D0%A0%D0%BE%D1%81%D0%B0%D1%82%D0%BE%D0%BC/",),
        ("LEU",),
        language="ru",
        parser="nh_interfax",
    ),
    AviationSource(
        "cms_newsroom",
        "CMS / Newsroom Articles",
        "cms.gov",
        ("https://www.cms.gov/newsroom/articles",),
        ("TEM", "NTRA"),
        transport="urllib",
        parser="nh_cms_news",
        route="us-standard-5",
    ),
    AviationSource(
        "cms_medicare_coverage",
        "CMS / National Medicare Coverage Documents",
        "cms.gov",
        (CMS_REPORT,),
        ("TEM", "NTRA"),
        transport="urllib",
        parser="nh_cms_coverage",
        route="us-standard-5",
    ),
    AviationSource(
        "genomeweb_news",
        "GenomeWeb / Latest News",
        "genomeweb.com",
        ("https://www.genomeweb.com/news/",),
        ("TEM", "NTRA"),
        parser="nh_genome",
    ),
    AviationSource(
        "medtech_dive_diagnostics",
        "MedTech Dive / Diagnostics",
        "medtechdive.com",
        ("https://www.medtechdive.com/topic/diagnostics/",),
        ("TEM", "NTRA"),
        transport="urllib",
        parser="nh_medtech",
    ),
    AviationSource(
        "acla_news",
        "American Clinical Laboratory Association / All News",
        "acla.com",
        ("https://www.acla.com/news",),
        ("TEM", "NTRA"),
        parser="nh_wp",
    ),
    AviationSource(
        "tem_customer_news",
        "TEM Customer Press Releases / Merck & Moderna (TEM)",
        "merck.com",
        ("https://www.merck.com/media/news/", "https://news.modernatx.com/"),
        ("TEM",),
        parser="nh_tem",
        domains=("merck.com", "modernatx.com", "feeds.issuerdirect.com", "accessnewswire.com"),
    ),
    AviationSource(
        "ntra_customer_news",
        "NTRA Customer Press Releases / Genentech & Roche (NTRA)",
        "gene.com",
        ("https://www.gene.com/media/press-releases", "https://www.roche.com/media/releases"),
        ("NTRA",),
        parser="nh_ntra",
        domains=("gene.com", "roche.com"),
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
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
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
                "properties": {"discovery_mode": {"const": "http_listing"}},
                "additionalProperties": False,
            },
            distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True),
        )
        for s in CATALOG
    ]


def listing_recipes():
    from .public_listing import Listing

    result = {}
    for s in CATALOG:
        entries = []
        for i, feed in enumerate(s.urls):
            url, parser, route, method = feed, s.parser, s.route, "GET"
            if s.source_id == "leu_nuclear_partners":
                parser = ("nh_oklo", "nh_nir", "nh_radiant", "nh_antares", "nh_khnp")[i]
                if i == 1:
                    route = "us-standard-5"
            elif s.source_id == "cms_medicare_coverage":
                url = CMS_DATA
            elif s.source_id == "genomeweb_news":
                url = GENOME_API
            elif s.source_id == "acla_news":
                url = "https://www.acla.com/wp-json/wp/v2/posts?per_page=30&_fields=id,link,date_gmt,modified_gmt,title,excerpt,categories"
            elif s.source_id == "tem_customer_news":
                parser = ("nh_wp", "nh_mrna")[i]
                url = (
                    "https://www.merck.com/wp-json/wp/v2/news_item?per_page=30&_fields=id,link,date_gmt,modified_gmt,title,excerpt"
                    if i == 0
                    else MRNA_API
                )
                route = "us-standard-5" if i == 0 else "direct"
            elif s.source_id == "ntra_customer_news":
                parser = ("nh_gene", "nh_roche")[i]
                if i == 1:
                    url = ROCHE_API + "?category=media&page=1"
            entries.append(
                Listing(
                    feed,
                    url,
                    parser,
                    route=route,
                    transport=s.transport,
                    method=method,
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        result[s.source_id] = tuple(entries)
    return result


def body_spec(spec, url):
    if not spec.accepts(url):
        raise ValueError("nuclear_health_body_host_not_approved")
    host = urlsplit(url).hostname.removeprefix("www.")
    route = spec.route
    if host in {"investors.x-energy.com", "merck.com"}:
        route = "us-standard-5"
    return replace(spec, domain=host, route=route)


LEU_INDUSTRY = {s.source_id for s in CATALOG if "LEU" in s.tickers} | {
    "corporate_ir_press_releases",
    "doe_energy_news",
    "world_nuclear_news",
    "ans_nuclear_newswire",
    "nrc_news_releases",
    "exim_news",
    "whitehouse_presidential_actions",
    "power_magazine_energy",
    "power_engineering_energy",
    "nrc_event_notifications",
}
MEDICAL = {
    "corporate_ir_press_releases",
    "fda_release",
    "fiercebiotech_biotech",
    "stat_biotech_trials",
    "endpoints_biopharma",
}


def subscription_ids(sources, ticker):
    if ticker == "CEG":
        return {"nucnet_news"}
    if ticker not in {"LEU", "TEM", "NTRA"}:
        return None
    from .polling_cadence import RETIRED_SOURCES

    meta = json.loads(Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8"))[
        "sources"
    ]
    industry = (
        LEU_INDUSTRY
        if ticker == "LEU"
        else MEDICAL | {s.source_id for s in CATALOG if ticker in s.tickers}
    )
    return industry | {
        s.source_id
        for s in sources
        if s.enabled
        and s.delivery_mode == "production"
        and s.source_id not in RETIRED_SOURCES
        and meta.get(s.source_id, {}).get("applicability") == "GLOBAL"
    }
