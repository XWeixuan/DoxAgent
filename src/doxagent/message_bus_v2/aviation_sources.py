"""ACHR aviation publishers on existing HTTP discovery, BODY and source ownership."""

from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)
from .technology_sources import TechnologySource

AW_ENTRIES = {
    "RKLB": "https://aviationweek.com/term/rocket-lab",
    "ACHR": "https://aviationweek.com/taxonomy/term/431",
    "ASTS": "https://aviationweek.com/term/ast-spacemobile",
    "FLY": "https://aviationweek.com/term/firefly-aerospace",
}
ARCHER_API = (
    "https://investors.archer.com/feed/PressRelease.svc/GetPressReleaseList"
    "?LanguageId=1&bodyType=0&pressReleaseDateFilter=1&categoryId=00000000-0000-0000-0000-000000000000"
    "&year=-1&pageNumber=0&pageSize=30&includeTags=true"
)
WP_FIELDS = "id,date_gmt,modified_gmt,link,title,excerpt"


@dataclass(frozen=True)
class AviationSource(TechnologySource):
    mode: AcquisitionMode = AcquisitionMode.BY_DISTRIBUTION
    domains: tuple[str, ...] = ()

    def accepts(self, url):
        p = urlsplit(url)
        return (
            p.scheme == "https"
            and not p.username
            and any(
                p.hostname == d or (p.hostname or "").endswith("." + d)
                for d in (self.domains or (self.domain,))
            )
        )


CATALOG = (
    AviationSource(
        "faa_press_releases",
        "FAA / Press Releases & General Statements",
        "faa.gov",
        ("https://www.faa.gov/newsroom/press_releases",
         "https://www.faa.gov/newsroom/statements/general-statements"),
        ("ACHR",),
        parser="aviation_faa",
    ),
    AviationSource(
        "ain_futureflight",
        "Aviation International News / FutureFlight",
        "ainonline.com",
        ("https://www.ainonline.com/section/future-flight?page=0",),
        ("ACHR",),
        route="us-standard-5",
        parser="aviation_ain",
    ),
    AviationSource(
        "achr_related_newsrooms",
        "ACHR Subsidiaries & Partners / Newsrooms (ACHR)",
        "insitu.com",
        (
            "https://www.insitu.com/news",
            "https://wisk.aero/newsroom",
            "https://www.skygrid.com/category/press-release/",
            "https://www.anduril.com/news",
            "https://www.stellantis.com/en/news/press-releases",
        ),
        ("ACHR",),
        parser="aviation_related",
        mode=AcquisitionMode.BY_TICKER,
        domains=("insitu.com", "wisk.aero", "skygrid.com", "anduril.com", "stellantis.com"),
    ),
    AviationSource(
        "evtol_insights_news",
        "eVTOL Insights / News (ACHR)",
        "evtolinsights.com",
        ("https://evtolinsights.com/category/news/",),
        ("ACHR",),
        route="us-standard-5",
        parser="aviation_wp",
    ),
    AviationSource(
        "war_zone_air",
        "The War Zone / Air (ACHR)",
        "twz.com",
        ("https://www.twz.com/category/air",),
        ("ACHR",),
        parser="aviation_wp",
    ),
)
UPGRADES = (
    AviationSource(
        "aviationweek_rocketlab",
        "Aviation Week / Ticker-specific",
        "aviationweek.com",
        tuple(AW_ENTRIES.values()),
        tuple(AW_ENTRIES),
        route="us-standard-5",
        parser="aviation_week",
        mode=AcquisitionMode.BY_TICKER,
    ),
    AviationSource(
        "breakingdefense_space",
        "Breaking Defense / Space & Air Warfare",
        "breakingdefense.com",
        (
            "https://breakingdefense.com/category/space/",
            "https://breakingdefense.com/category/air/",
        ),
        ("RKLB", "ACHR"),
        route="de-standard-1",
        parser="aviation_breaking",
    ),
)
SOURCES = {s.source_id: s for s in (*CATALOG, *UPGRADES)}


def initial_sources():
    return [
        SourceDefinition(
            source_id=s.source_id,
            display_name=s.name,
            kind=SourceKind.CRAWLER,
            adapter_ref="builtin:technology_public@1",
            acquisition_mode=s.mode,
            content_language="en",
            entry_url=s.urls[0],
            scheduler_group="technology." + s.domain,
            scheduler_constraints=SchedulerConstraints(
                max_concurrency=2, minimum_request_gap_seconds=0.5
            ),
            default_polling_config=PollingConfig(target_interval_seconds=20),
            distribution_policy=DistributionPolicy(
                jev_enabled=s.mode.shared_distribution, require_complete_body=True
            ),
            default_parameters={"discovery_mode": "http_listing"},
            parameter_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {"discovery_mode": {"const": "http_listing"}},
            },
        )
        for s in CATALOG
    ]


def listing_recipes():
    from .public_listing import Listing

    rows = {}
    for s in (*CATALOG, *UPGRADES):
        recipes = []
        for u in s.urls:
            url, parser, method = u, s.parser, "GET"
            host = urlsplit(u).hostname.removeprefix("www.")
            if host in {"insitu.com", "skygrid.com", "twz.com", "evtolinsights.com"}:
                parser = "aviation_wp"
                path = (
                    "news?"
                    if host == "insitu.com"
                    else "posts?categories="
                    + {"skygrid.com": "8", "twz.com": "236307", "evtolinsights.com": "2"}[host]
                    + "&"
                )
                url = (
                    "https://"
                    + urlsplit(u).hostname
                    + "/wp-json/wp/v2/"
                    + path
                    + "per_page=30&orderby=date&order=desc&_fields="
                    + WP_FIELDS
                )
            if host == "wisk.aero":
                parser = "aviation_wisk"
            if host == "ainonline.com":
                url, method = "https://www.ainonline.com/api/futureflight", "POST"
            if host == "faa.gov" and "general-statements" in u:
                parser = "fly_faa_statements"
            if host == "aviationweek.com":
                method = "POST"
            if host == "anduril.com":
                parser, method = "aviation_anduril", "POST"
            if host == "stellantis.com":
                parser = "aviation_stellantis"
            recipes.append(
                Listing(
                    u,
                    url,
                    parser,
                    route=s.route,
                    method=method,
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        rows[s.source_id] = tuple(recipes)
    return rows


def select_recipes(source_id, recipes, binding):
    if source_id != "aviationweek_rocketlab":
        return recipes
    if binding is None or binding.ticker not in AW_ENTRIES:
        raise ValueError("aviationweek_ticker_entry_not_configured")
    return tuple(r for r in recipes if r.feed == AW_ENTRIES[binding.ticker])


def body_spec(spec, url):
    if not spec.accepts(url):
        raise ValueError("aviation_article_host_not_approved")
    return replace(spec, domain=urlsplit(url).hostname.removeprefix("www."))


INDUSTRY = {s.source_id for s in (*CATALOG, *UPGRADES)} | {
    "dod_contracts",
    "dod_releases",
    "defensescoop_drones",
    "shephard_uncrewed",
    "army_news_releases",
    "darpa_news",
    "corporate_ir_press_releases",
}


def subscription_ids(sources, ticker):
    if ticker != "ACHR":
        return None
    import json
    from pathlib import Path

    metadata = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8")
    )["sources"]
    return INDUSTRY | {
        s.source_id
        for s in sources
        if s.enabled
        and s.delivery_mode == "production"
        and metadata.get(s.source_id, {}).get("applicability") == "GLOBAL"
        and (s.source_id != "newswire_rss" or s.default_parameters.get("rss_urls"))
    }
