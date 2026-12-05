"""Quantum/security publishers on the existing public HTTP collection and BODY lanes."""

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

TICKERS = ("LAES", "QUBT")
PQC = "https://csrc.nist.gov/projects/post-quantum-cryptography/news"
GENESIS = "https://www.energy.gov/undersecretaryforscience/genesis-mission/listings/genesis-mission-news?page=0"
TQI_SECURITY = "https://thequantuminsider.com/category/quantum-security/feed/"
WP_FIELDS = "id,date_gmt,modified_gmt,link,title,excerpt,categories"


@dataclass(frozen=True)
class QuantumSource(TechnologySource):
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
    QuantumSource(
        "nsa_press_releases",
        "NSA / Press Releases & Statements",
        "nsa.gov",
        ("https://www.nsa.gov/Press-Room/Press-Releases-Statements/",),
        (*TICKERS, "IONQ"),
        parser="quantum_nsa",
        mode=AcquisitionMode.BY_TICKER,
    ),
    QuantumSource(
        "doe_genesis_news",
        "DOE Office of Science / Genesis Mission",
        "energy.gov",
        (GENESIS,),
        (*TICKERS, "IONQ"),
        parser="quantum_doe",
    ),
    QuantumSource(
        "frontier_ai_labs",
        "Frontier AI Labs / Anthropic, OpenAI & Google",
        "anthropic.com",
        ("https://www.anthropic.com/news", "https://openai.com/news/", "https://blog.google/feed/"),
        (*TICKERS, "IONQ"),
        parser="quantum_labs",
        domains=("anthropic.com", "openai.com", "blog.google", "claude.com"),
    ),
    QuantumSource(
        "cyberscoop_news",
        "CyberScoop / News",
        "cyberscoop.com",
        ("https://cyberscoop.com/feed/",),
        (*TICKERS, "IONQ"),
        parser="quantum_wp",
    ),
    QuantumSource(
        "sett_actualidad",
        "SETT / Actualidad (LAES)",
        "sett.gob.es",
        ("https://sett.gob.es/actualidad/",),
        ("LAES",),
        language="es",
        parser="quantum_wp",
    ),
    QuantumSource(
        "wisekey_press_releases",
        "WISeKey / WISeQey Press Releases (LAES)",
        "wisekey.com",
        ("https://www.wisekey.com/press/",),
        ("LAES",),
        parser="quantum_wisekey",
        mode=AcquisitionMode.BY_TICKER,
    ),
    QuantumSource(
        "photonics_news",
        "Photonics Spectra / Industry News (QUBT)",
        "photonics.com",
        ("https://www.photonics.com/p2/Photonics-News",),
        ("QUBT",),
        parser="quantum_photonics",
    ),
    QuantumSource(
        "poet_ciena_press_releases",
        "POET / Ciena Press Releases (QUBT)",
        "poet-technologies.com",
        (
            "https://www.poet-technologies.com/news-media",
            "https://www.ciena.com/about/newsroom/press-releases",
        ),
        ("QUBT",),
        parser="quantum_partners",
        domains=("poet-technologies.com", "ciena.com", "blueplanet.com"),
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

    result = {}
    for s in CATALOG:
        rr = []
        for u in s.urls:
            url, parser, method, route = u, s.parser, "GET", s.route
            if s.source_id == "doe_genesis_news":
                method = "POST"
            if s.source_id == "frontier_ai_labs":
                parser = (
                    "quantum_anthropic"
                    if "anthropic.com" in u
                    else "quantum_openai"
                    if "openai.com" in u
                    else "quantum_google"
                )
                if parser == "quantum_openai":
                    method, route = "POST", "us-standard-5"
                if parser == "quantum_google":
                    url = "https://blog.google/api/v2/latest/?category=short-post%2Carticle&hero_size=medium&image_format=webp&site_id=2&cursor=1&paginate=30"
            if s.source_id == "photonics_news":
                url, parser = "https://www.photonics.com/RSS.aspx", "quantum_feed"
            if s.source_id in {"cyberscoop_news", "sett_actualidad"}:
                url = (
                    "https://"
                    + s.domain
                    + "/wp-json/wp/v2/posts?per_page=30&orderby=date&order=desc&_fields="
                    + WP_FIELDS
                )
            if s.source_id == "wisekey_press_releases":
                method = "POST"
            rr.append(
                Listing(
                    u,
                    url,
                    parser,
                    route=route,
                    method=method,
                    rss_fallback=False,
                    cache_diagnostic_only=True,
                )
            )
        result[s.source_id] = tuple(rr)
    return result


def body_spec(spec, url):
    host = urlsplit(url).hostname.removeprefix("www.")
    if not spec.accepts(url):
        raise ValueError("quantum_body_host_not_approved")
    return replace(spec, domain=host, route="us-standard-5" if host == "openai.com" else spec.route)


COMMON_INDUSTRY = {
    "dod_contracts",
    "dod_releases",
    "darpa_news",
    "national_quantum_initiative",
    "nist_news",
    "nsf_news",
    "quantum_computing_report",
    "quantum_zeitgeist",
    "quantum_insider",
    "register_software_cloud_security",
    "whitehouse_presidential_actions",
    "cyberscoop_news",
    "frontier_ai_labs",
    "doe_genesis_news",
    "nsa_press_releases",
}
IONQ_ADDITIONS = {
    "nsa_press_releases",
    "doe_genesis_news",
    "frontier_ai_labs",
    "cyberscoop_news",
    "register_software_cloud_security",
    "whitehouse_presidential_actions",
}


def subscription_ids(sources, ticker):
    if ticker not in TICKERS:
        return None
    import json
    from pathlib import Path

    metadata = json.loads(
        Path(__file__).with_name("source_catalog.json").read_text(encoding="utf8")
    )["sources"]
    excluded = {"reuters_site_search", "investing_ticker_news", "investorshub_ticker_news"}
    if ticker == "LAES":
        excluded.add("barrons_ticker_news")
    return (
        COMMON_INDUSTRY
        | {"corporate_ir_press_releases"}
        | {s.source_id for s in CATALOG if ticker in s.tickers}
        | {
            s.source_id
            for s in sources
            if s.enabled
            and s.delivery_mode == "production"
            and metadata.get(s.source_id, {}).get("applicability") == "GLOBAL"
            and (s.source_id != "newswire_rss" or s.default_parameters.get("rss_urls"))
            and s.source_id not in excluded
        }
    )
