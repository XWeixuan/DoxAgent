"""Shared low-cost technology/quantum feeds, with independent endpoint checkpoints."""

from __future__ import annotations

import asyncio
import time
from .publisher_http import network_timeout, source_http_scope, HTTP_SOURCE
from dataclasses import dataclass, replace
from datetime import timedelta
from html import unescape
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from lxml import html

from .industry_sources import _feed_link, _feed_time, _message, _xml_child_text
from .schema import (
    AcquisitionFailure,
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    PollResult,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
    canonical_json,
    sha256_text,
    utc_now,
)

COMMON = ("SNOW", "INTC", "MU", "COHR", "NBIS")
HARDWARE = ("INTC", "MU", "COHR", "NBIS", "BE")
REGISTER = "https://api.theregister.com/api/v1/article?orderBy=published&site_id=2&remapper=rss&limit=50&query="
QUANTUM_ZEITGEIST_FEEDS = tuple(
    "https://quantumzeitgeist.com/category/" + category + "/feed/"
    for category in (
        "quantum-computing-news", "quantum-computing-business-news",
        "quantum-companies", "quantum-funding", "quantum-policy",
    )
)


@dataclass(frozen=True)
class TechnologySource:
    source_id: str
    name: str
    domain: str
    urls: tuple[str, ...]
    tickers: tuple[str, ...]
    language: str = "en"
    route: str = "direct"
    parser: str = "rss"
    transport: str = "curl"

    def accepts(self, url):
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and not parsed.username
            and (
                parsed.hostname == self.domain
                or (parsed.hostname or "").endswith("." + self.domain)
            )
        )


FAMILIES = (
    TechnologySource(
        "quantum_computing_report",
        "Quantum Computing Report",
        "quantumcomputingreport.com",
        ("https://quantumcomputingreport.com/feed/",),
        ("IONQ",),
    ),
    TechnologySource(
        "quantum_insider",
        "The Quantum Insider / Business, National, Capital Markets & Quantum Security",
        "thequantuminsider.com",
        tuple(
            "https://thequantuminsider.com/category/" + path + "/feed/"
            for path in ("daily/business", "daily/national", "capital-markets", "quantum-security")
        ),
        ("IONQ",),
        route="us-standard-5",
    ),
    TechnologySource(
        "quantum_zeitgeist",
        "Quantum Zeitgeist",
        "quantumzeitgeist.com",
        QUANTUM_ZEITGEIST_FEEDS,
        ("IONQ",),
        route="jp-standard-6",
        transport="urllib",
    ),
    TechnologySource(
        "register_software_cloud_security",
        "The Register / Software, Cloud & Security",
        "theregister.com",
        (
            REGISTER + "tag:software",
            REGISTER + "(tag:off-prem%20OR%20tag:off_prem)",
            REGISTER + "tag:security",
        ),
        ("SNOW",),
        route="us-standard-5",
    ),
    TechnologySource(
        "venturebeat_software",
        "VentureBeat / Orchestration, Data & Security",
        "venturebeat.com",
        tuple(
            "https://venturebeat.com/category/" + path + "/feed"
            for path in ("orchestration", "data", "security")
        ),
        ("SNOW",),
    ),
    TechnologySource(
        "siliconangle_software",
        "SiliconANGLE / Big Data, Cloud & Security",
        "siliconangle.com",
        tuple(
            "https://siliconangle.com/category/" + path + "/feed/"
            for path in ("big-data", "cloud", "security")
        ),
        ("SNOW",),
    ),
    TechnologySource(
        "crn_cloud_security_datacenter",
        "CRN / Cloud, Security & Data Center",
        "crn.com",
        tuple(
            "https://www.crn.com/news/" + path + "/rss.xml"
            for path in ("cloud", "security", "data-center")
        ),
        ("SNOW",),
    ),
    TechnologySource(
        "darpa_news",
        "DARPA News",
        "darpa.mil",
        ("https://www.darpa.mil/rss.xml",),
        COMMON,
        route="us-standard-5",
    ),
    TechnologySource(
        "siliconangle_ai",
        "SiliconANGLE / AI",
        "siliconangle.com",
        ("https://siliconangle.com/category/ai/feed/",),
        COMMON,
    ),
    TechnologySource(
        "venturebeat_ai",
        "VentureBeat / AI",
        "venturebeat.com",
        ("https://venturebeat.com/category/ai/feed",),
        COMMON,
    ),
    TechnologySource(
        "sdxcentral_news",
        "SDxCentral / News",
        "sdxcentral.com",
        ("https://www.sdxcentral.com/news/",),
        COMMON,
        parser="sdxcentral",
        transport="browser",
    ),
    TechnologySource(
        "wccftech_hardware",
        "Wccftech / AI, Industry & Hardware",
        "wccftech.com",
        (
            "https://wccftech.com/topic/ai/feed/",
            "https://wccftech.com/topic/industry/feed/",
            "https://wccftech.com/department/hardware/feed/",
        ),
        HARDWARE,
        route="us-standard-5",
    ),
    TechnologySource(
        "technews_hardware",
        "TechNews / 半導體、AI",
        "technews.tw",
        (
            "https://technews.tw/category/semiconductor/feed/",
            "https://technews.tw/category/ai/feed/",
        ),
        HARDWARE,
        language="zh-Hant",
    ),
)
_COLUMNS = {
    "quantum_insider": (
        ("quantum_insider_business", "Business"),
        ("quantum_insider_national", "National"),
        ("quantum_insider_capital_markets", "Capital Markets"),
    ),
    "register_software_cloud_security": (
        ("register_software", "Software"),
        ("register_cloud", "Cloud"),
        ("register_security", "Security"),
    ),
    "venturebeat_software": (
        ("venturebeat_orchestration", "Orchestration"),
        ("venturebeat_data", "Data"),
        ("venturebeat_security", "Security"),
    ),
    "siliconangle_software": (
        ("siliconangle_big_data", "Big Data"),
        ("siliconangle_cloud", "Cloud"),
        ("siliconangle_security", "Security"),
    ),
    "crn_cloud_security_datacenter": (
        ("crn_cloud", "Cloud"),
        ("crn_security", "Security"),
        ("crn_data_center", "Data Center"),
    ),
    "wccftech_hardware": (
        ("wccftech_ai", "AI"),
        ("wccftech_industry", "Industry"),
        ("wccftech_hardware", "Hardware"),
    ),
    "technews_hardware": (("technews_semiconductor", "半導體"), ("technews_ai", "AI")),
}
# Retain old identities for queued BODY jobs and migration, never advertise them.
LEGACY_CATALOG = tuple(
    replace(
        spec,
        source_id=identity,
        name=spec.name if len(spec.urls) == 1 else spec.name.split(" / ")[0] + " / " + label,
        urls=(url,),
    )
    for spec in FAMILIES
    for url, (identity, label) in zip(
        spec.urls[:len(_COLUMNS[spec.source_id])] if spec.source_id in _COLUMNS else spec.urls[:1],
        _COLUMNS.get(spec.source_id, ((spec.source_id, spec.name.split(" / ")[-1]),)),
        strict=True,
    )
)
CATALOG = FAMILIES
SOURCES = {spec.source_id: spec for spec in (*LEGACY_CATALOG, *CATALOG)}


def endpoint_units(source):
    """Internal units share the external source and the publisher's HTTP pool."""
    return {"FEED:" + sha256_text(url)[:24]: url for url in source_specs()[source.source_id].urls}


def source_specs():
    from .index_changes import ID as index_id, SPEC as index_spec
    from .fintech_sources import SOURCES as fintech_sources
    from .biopharma_sources import SOURCES as biopharma_sources
    from .securities_sources import SOURCES as securities_sources
    from .materials_sources import SOURCES as materials_sources
    from .quantum_sources import SOURCES as quantum_sources
    from .aviation_sources import SOURCES as aviation_sources
    from .space_sources import SOURCES as space_sources
    from .mobility_datacenter_sources import SOURCES as md_sources
    from .nuclear_health_sources import SOURCES as nh_sources
    from .fly_sources import SOURCES as fly_sources
    from .hims_sources import SOURCES as hims_sources
    return {**SOURCES, **fintech_sources, **biopharma_sources, **securities_sources, **materials_sources, **quantum_sources, **aviation_sources, **space_sources, **hims_sources, **fly_sources, **nh_sources, **md_sources, index_id: index_spec}


def initial_sources():
    return [
        SourceDefinition(
            source_id=spec.source_id,
            display_name=spec.name,
            adapter_ref="builtin:technology_public@1",
            kind=SourceKind.CRAWLER if spec.parser != "rss" else SourceKind.API,
            acquisition_mode=AcquisitionMode.BY_DISTRIBUTION,
            content_language=spec.language,
            entry_url=spec.urls[0],
            scheduler_group="technology." + spec.domain,
            scheduler_constraints=SchedulerConstraints(
                max_concurrency=1 if spec.source_id == "quantum_zeitgeist" else 2,
                minimum_request_gap_seconds=2 if spec.source_id == "quantum_zeitgeist" else 0.5,
            ),
            default_polling_config=PollingConfig(target_interval_seconds=60, active_windows=[]),
            distribution_policy=DistributionPolicy(jev_enabled=True, require_complete_body=True),
            parameter_schema={"type": "object", "additionalProperties": False, "properties": {
                **({"rss_http_policy": {"type": "string", "enum": ["parallel", "http_primary"]}}
                   if spec.source_id == "register_software_cloud_security" else {}),
                **({"discovery_mode": {"type": "string", "enum": ["http_rss_race", "rss"] if spec.source_id == "quantum_insider" else ["http_listing", "rss"]}}
                   if spec.source_id in {"quantum_zeitgeist", "quantum_insider"} else {}),
            }},
            default_parameters={"discovery_mode": "http_rss_race" if spec.source_id == "quantum_insider" else "http_listing"} if spec.source_id in {"quantum_zeitgeist", "quantum_insider"} else {},
        )
        for spec in CATALOG
    ]


@dataclass
class Capture:
    status: int
    url: str
    text: str
    headers: dict
    raw_bytes: bytes | None = None
    request_started_at: str | None = None
    latency_ms: int | None = None


class TechnologyHttp:
    """Reuse inside a publisher; isolate failures between unrelated publishers."""

    def __init__(self, session=None, *, purpose="CRAWLER", browser_client=None):
        from .publisher_http import PublisherClients
        from .http_routes import VerifiedRoutes
        self.routes = VerifiedRoutes()
        self.clients = PublisherClients(session=session)
        self.session = session  # Injection compatibility; production clients are publisher-local.
        from .execution_capacity import sized
        self.stdlib_slots = asyncio.Semaphore(sized(4,16))
        self.purpose = purpose
        self.browser_client = browser_client

    @staticmethod
    def _decode_public_gzip(capture, *, binary=False):
        """Decode the tested public-feed encoding within the existing 4 MiB bound."""
        import gzip
        import io
        from email.message import Message

        raw = capture.raw_bytes or b""
        encoding = capture.headers.get("content-encoding", "").strip().lower()
        if encoding == "gzip":
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                raw = stream.read(4 * 1024 * 1024 + 1)
        elif encoding not in {"", "identity"}:
            raise ValueError("unsupported_public_feed_encoding")
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("technology_response_exceeds_4mib")
        message = Message()
        message["content-type"] = capture.headers.get("content-type", "")
        return replace(capture, body="" if binary else raw.decode(
            message.get_content_charset() or "utf-8", errors="replace"),
            bytes_received=len(raw), raw_bytes=raw if binary else None)

    async def _browser_fetch(self, url, spec):
        from doxagent.settings import DoxAgentSettings
        from doxagent.site_strategy.client import SiteAccessClient, SiteAccessError
        from doxagent.site_strategy.schema import AccessRequest, AccessMode, SitePurpose
        from doxagent.site_strategy.tokens import read_token
        from .schema import new_id

        if not spec.accepts(url):
            raise ValueError("technology_browser_host_not_approved")
        if self.browser_client is None:
            settings = DoxAgentSettings()
            self.browser_client = SiteAccessClient(settings.site_access_url, token=read_token(
                settings.site_access_worker_token, settings.site_access_worker_token_file))
        result = await self.browser_client.execute(AccessRequest(
            operation_id=new_id("technology"), origin_scope_id=f"source:{spec.source_id}",
            purpose=SitePurpose(self.purpose), url=url, mode=AccessMode.BROWSER,
            remaining_budget_ms=90_000))
        if result.disposition.value != "SUCCESS":
            raise SiteAccessError(result)
        from doxagent.content_enrichment.managed import physical_request_started_at
        return Capture(result.status_code or 200, result.final_url or url,
                       result.body, result.headers,
                       request_started_at=physical_request_started_at(result))

    async def fetch(self, url, spec, *, headers=None, method="GET", json_body=None, form_body=None, binary=False, timeout_seconds=None):
        if form_body is not None and spec.transport != "curl":
            raise ValueError("technology_form_requires_curl_transport")
        if spec.transport == "browser":
            return await self._browser_fetch(url, spec)
        from .http_routes import HTTP_EGRESSES
        from .publisher_http import HTTP_CONTEXT, http_budget
        from .schema import utc_now
        from .storage_lane import StorageLane

        async with network_timeout(timeout_seconds or 15):
            for _ in range(4):
                if not spec.accepts(url):
                    raise ValueError("technology_redirect_host_not_approved")
                purpose = HTTP_CONTEXT.get() or ("body" if self.purpose == "BODY" else "collector")
                key = (spec.source_id, urlsplit(url).hostname, purpose, spec.route)
                route = self.routes.select(key)
                if spec.transport == "urllib":
                    import json
                    from urllib.parse import urlencode
                    from .corporate_ir.http import PublicHttp
                    from .publisher_http import joint_permits
                    async with joint_permits(self.stdlib_slots, http_budget("collector"),source=HTTP_SOURCE.get()):
                        extra_headers = {'Content-Type':'application/json'} if json_body is not None else {'Content-Type':'application/x-www-form-urlencoded'} if form_body is not None else {}
                        data = json.dumps(json_body).encode() if json_body is not None else urlencode(form_body).encode() if form_body is not None else None
                        options = {**({'method':method} if method != 'GET' else {}),
                                   **({'data':data} if data is not None else {}),
                                   **({'binary':True} if binary else {})}
                        # QZ's approved POST feed was verified byte-identical with gzip.
                        # Do not change the shared IR transport or other publishers.
                        compressed = (spec.source_id == "quantum_zeitgeist"
                            and method == "POST" and url in spec.urls)
                        request_headers = {"User-Agent": "Mozilla/5.0",
                            **({"Accept-Encoding": "gzip"} if compressed else {}),
                            **extra_headers, **(headers or {})}
                        if compressed:
                            options["binary"] = True
                        def read():
                            started=time.monotonic()
                            result=PublicHttp._stdlib_read(url,request_headers,HTTP_EGRESSES[route],**options)
                            if compressed:
                                result = self._decode_public_gzip(result, binary=binary)
                            return result,int((time.monotonic()-started)*1000)
                        try:
                            result,access_ms = await StorageLane._execute(read,(),{})
                        except OSError as exc:
                            self.routes.failed(key, route, exc)
                            raise
                    capture = Capture(result.status, result.url, result.body, result.headers,
                                      getattr(result,'raw_bytes',None),latency_ms=access_ms)
                else:
                    data, oversized = bytearray(), False
                    def receive(chunk):
                        nonlocal oversized
                        if len(data) + len(chunk) > 4 * 1024 * 1024:
                            oversized = True
                            return 0
                        data.extend(chunk)
                        return len(chunk)
                    try:
                        response = await self.clients.request(
                            (spec.domain, route), method, url,
                            proxy=HTTP_EGRESSES[route], headers=headers or None,
                            allow_redirects=False, content_callback=receive,
                            **({"timeout": timeout_seconds} if timeout_seconds is not None else {}),
                            **({"json": json_body} if json_body is not None else {}),
                            **({"data": form_body} if form_body is not None else {}))
                    except Exception as exc:
                        self.routes.failed(key, route, exc)
                        if oversized:
                            raise ValueError("technology_response_exceeds_4mib") from None
                        raise
                    if oversized:
                        raise ValueError("technology_response_exceeds_4mib")
                    capture = Capture(response.status_code, url,
                        '' if binary else bytes(data).decode("utf-8", errors="replace"),
                        {k.lower(): v for k, v in response.headers.items()},
                        bytes(data) if binary else None,
                        request_started_at=getattr(response, "bus_sent_at", None),
                        latency_ms=int(response.elapsed.total_seconds()*1000) if hasattr(getattr(response,"elapsed",None),"total_seconds") else None)
                    event = getattr(response, "bus_request_event", None)
                    if event is not None:
                        event.update(response_received_at=utc_now().isoformat(),
                                     status_code=capture.status)
                if capture.status in {301, 302, 303, 307, 308}:
                    url = urljoin(url, capture.headers["location"])
                    continue
                # Composite listings may POST to an API behind a GET entry page.
                # Evidence must match the actual request, including warm polls
                # that no longer need the bootstrap GETs.
                capture.request_method = method
                return capture
        raise ValueError("technology_redirect_limit")

    async def close(self):
        await self.clients.close()
        if self.browser_client is not None:
            await self.browser_client.close()


def plain(text):
    return " ".join(html.fromstring("<div>" + (text or "") + "</div>").text_content().split())


def article(spec, url, title, date, now, *, summary=None, payload=None):
    if not spec.accepts(url):
        return None
    parsed = urlsplit(url)
    canonical = urlunsplit(("https", parsed.netloc.lower(), parsed.path, "", ""))
    published, basis = _feed_time(date, language=spec.language, now=now)
    message = _message(
        source=spec.name.split(" / ")[0],
        url=canonical,
        title=unescape(plain(title)),
        summary=plain(summary) if summary else None,
        published_at=published,
        basis=basis,
        language=spec.language,
        payload=payload or {},
    )
    message.metadata.update(
        provider="technology_public", language=spec.language, body_access_scope="public"
    )
    return message


def parse_listing(spec, raw, url, now):
    rows = {}
    if spec.parser == "rss" or spec.source_id == 'unchained_crypto':
        doc = ET.fromstring(raw)
        if doc.tag.rsplit("}", 1)[-1] not in {"rss", "feed", "RDF"}:
            raise ValueError("technology_not_a_feed")
        for item in [*doc.findall(".//item"), *doc.findall(".//{*}entry")]:
            if spec.source_id == "eu_council_space" and not any(
                (node.text or "").strip() == "Space" for node in item.findall("category")
            ):
                continue
            link, title = _feed_link(item), _xml_child_text(item, {"title"})
            if not link or not title:
                continue
            content = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
            updated = _xml_child_text(item, {"updated"})
            message = article(
                spec,
                link,
                title,
                None if spec.source_id == "eu_council_space" else _xml_child_text(item, {"pubDate", "published", "date", "updated"}),
                now,
                summary=_xml_child_text(item, {"summary", "description"}),
                payload={
                    "feed_url": url,
                    "guid": _xml_child_text(item, {"guid", "id"}),
                    "content_hash": sha256_text(plain(content)) if content else None,
                    "updated_at": updated,
                },
            )
            if message:
                if spec.source_id in {'sbcamericas_prediction_markets','unchained_crypto'} and content:
                    message.raw_payload.update(native_html=content, native_article_url=message.url)
                rows[message.url] = message
    else:
        doc = html.fromstring(raw)
        for card in doc.xpath(
            '//article[contains(concat(" ",normalize-space(@class)," ")," card ")]'
        ):
            links = card.xpath('.//a[@itemprop="name headline"][@href]')
            dates = card.xpath('.//time[@itemprop="datePublished"]/@datetime')
            if not links or not dates:
                continue
            if not urlsplit(urljoin(url, links[0].get("href"))).path.startswith("/news/"):
                continue
            message = article(
                spec,
                urljoin(url, links[0].get("href")),
                links[0].text_content(),
                dates[0],
                now,
                summary=" ".join(card.xpath('.//*[@itemprop="description"]//text()')),
            )
            if message:
                rows[message.url] = message
    if not rows and spec.source_id != "eu_council_space":
        raise ValueError("technology_listing_empty_or_changed")
    return list(rows.values())


class TechnologyAdapter:
    def __init__(self, http=None, *, sources=None, parser=None):
        self.http = http or TechnologyHttp()
        self.sources = sources if sources is not None else source_specs()
        self.parse_listing = parser or parse_listing

    async def close(self):
        await self.http.close()

    async def poll(self, context):
        if context.source.source_id == "eu_council_space":
            return await self.poll_shared(context)
        raise ValueError("technology_source_requires_shared_poll")

    async def poll_shared(self, context):
        spec = self.sources[context.source.source_id]
        if context.acquisition_unit != "SHARED":
            units = {"FEED:" + sha256_text(url)[:24]: url for url in spec.urls}
            spec = replace(spec, urls=(units[context.acquisition_unit],))
        states = {
            key: dict(value) for key, value in context.checkpoint.get("endpoints", {}).items()
        }
        messages, failures, receipts, success = {}, [], [], []
        now = context.requested_at

        async def one(url):
            state = states.setdefault(url, {})
            from datetime import datetime

            if state.get('retry_at') and str(state.get('error','')).startswith(('TimeoutError:','RequestsError:','ConnectionError:')):
                # Previous program/transport backoffs could silence an otherwise
                # healthy publisher for fifteen minutes after client recovery.
                state['retry_at']=min(datetime.fromisoformat(state['retry_at']),now+timedelta(seconds=5)).isoformat()

            if state.get("retry_at") and now < datetime.fromisoformat(state["retry_at"]):
                receipts.append({"url": url, "status": "backoff", "retry_at": state["retry_at"]})
                return
            refresh_targets = bool(getattr(context,"force_refresh",False) or context.window_cutoff is not None)
            refresh = (
                getattr(context, "force_refresh", False)
                or
                context.window_cutoff is not None
                or not state.get("refresh_at")
                or now >= datetime.fromisoformat(state["refresh_at"])
            )
            try:
                headers = {}
                if state.get("baseline") and not refresh:
                    headers = {
                        key: state[value]
                        for key, value in (
                            ("If-None-Match", "etag"),
                            ("If-Modified-Since", "last_modified"),
                        )
                        if state.get(value)
                    }
                async with (context.request_permit() if spec.transport == "browser" else source_http_scope(context.request_permit)):
                    capture = await self.http.fetch(url, spec, headers=headers)
                    if capture.status == 304 and not state.get("baseline"):
                        capture = await self.http.fetch(url, spec)
                if capture.status == 304 and not state.get("baseline"):
                    raise ValueError("technology_304_without_baseline")
                if capture.status == 304:
                    rows = []
                elif capture.status != 200:
                    from doxagent.content_enrichment.transport import retry_after

                    delay = retry_after(capture.headers.get("retry-after"))
                    if capture.status == 429:
                        delay = max(60, delay or 0)
                    if delay:
                        # Retry-After starts when the response arrives, not before
                        # publisher admission and transport have consumed time.
                        state["retry_at"] = (utc_now() + timedelta(seconds=max(60, delay))).isoformat()
                    exc = ValueError(f"technology_http_{capture.status}")
                    if capture.status == 429:
                        exc.reason_code = 'HTTP_RATE_LIMIT'
                    raise exc
                else:
                    rows = await asyncio.to_thread(
                        self.parse_listing, spec, capture.text, capture.url, now
                    )
                    state.update(
                        baseline=True,
                        etag=capture.headers.get("etag"),
                        last_modified=capture.headers.get("last-modified"),
                    )
                seen = dict(state.get("seen", {}))
                first_seen = dict(state.get("first_seen", {}))
                for message in rows:
                    if message.publication_time_basis == "UNKNOWN_FIRST_SEEN":
                        message.published_at = datetime.fromisoformat(
                            first_seen.setdefault(message.url, now.isoformat())
                        )
                    signature = sha256_text(
                        canonical_json(
                            [
                                message.title,
                                message.summary,
                                message.published_at.isoformat(),
                                message.raw_payload.get("content_hash"),
                                message.raw_payload.get("updated_at"),
                            ]
                        )
                    )
                    if refresh_targets or seen.get(message.url) != signature:
                        messages[message.url] = message
                    seen[message.url] = signature
                if rows:
                    dated = [m for m in rows if m.publication_time_basis != "UNKNOWN_FIRST_SEEN"]
                    oldest = min(dated, key=lambda m: m.published_at) if dated else None
                    state.update(
                        oldest=oldest.published_at.isoformat() if oldest else None,
                        oldest_basis=oldest.publication_time_basis if oldest else None,
                    )
                state.update(
                    seen=dict(list(seen.items())[-256:]),
                    first_seen=dict(list(first_seen.items())[-256:]),
                    last_success_at=now.isoformat(),
                    failures=0,
                    error=None,
                    retry_at=None,
                )
                if refresh:
                    state["refresh_at"] = (now + timedelta(minutes=5)).isoformat()
                lower = context.window_start or now - timedelta(minutes=30)
                success.append(
                    bool(state.get("oldest"))
                    and (
                        datetime.fromisoformat(state["oldest"]).date() < lower.date()
                        if state.get("oldest_basis") == "DATE"
                        else datetime.fromisoformat(state["oldest"]) <= lower
                    )
                )
                receipts.append(
                    {
                        "url": url,
                        "http_status": capture.status,
                        "items": len(rows),
                        "route": spec.route,
                    }
                )
            except Exception as exc:
                if spec.transport == "browser":
                    from doxagent.site_strategy.client import SiteAccessError
                    if isinstance(exc, SiteAccessError):
                        raise
                state["failures"] = state.get("failures", 0) + 1
                state["error"] = type(exc).__name__ + ":" + str(exc)[:180]
                state.setdefault("retry_at", None)
                if not state["retry_at"] or datetime.fromisoformat(state["retry_at"]) <= now:
                    state["retry_at"] = (
                        now + timedelta(seconds=5)
                    ).isoformat()
                failures.append(
                    AcquisitionFailure(
                        source_id=spec.source_id,
                        binding_id="shared:" + spec.source_id,
                        ticker="*",
                        error_code=getattr(exc, 'reason_code', 'TECHNOLOGY_ENDPOINT_FAILED'),
                        error_message=state["error"],
                        raw_hash=sha256_text(url),
                        original_payload={"endpoint": url, "retry_at": state["retry_at"]},
                    )
                )

        await asyncio.gather(*(one(url) for url in spec.urls))
        retries = [
            __import__("datetime").datetime.fromisoformat(s["retry_at"])
            for s in states.values()
            if s.get("retry_at")
        ]
        return PollResult(
            messages=list(messages.values()),
            next_checkpoint={"endpoints": states},
            recovery_delta={'endpoints':{url:{k:value for k,value in state.items()
                if k in {'failures','error','retry_at'}} for url,state in states.items()}},
            failures=failures,
            acquisition_metadata={
                "endpoints": receipts,
                "partial_endpoint_failures": len(failures),
            },
            window_coverage="COMPLETE"
            if len(success) == len(spec.urls) and all(success)
            else "PARTIAL",
            window_done=bool(success),
            site_access_deferred=not success,
            site_access_deferred_reason="publisher_endpoint_backoff" if not success else None,
            site_access_retry_not_before=min(retries) if not success and retries else None,
        )
