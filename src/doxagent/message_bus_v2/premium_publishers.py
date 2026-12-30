"""Two global publisher feeds, on the existing Massive Collector and BODY path."""

import asyncio
import base64
import hashlib
import json
import os
import re
from dataclasses import replace
from html import escape
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlunsplit
from xml.etree import ElementTree as ET

from lxml import html

from .industry_sources import _feed_link, _feed_time, _xml_child_text
from .schema import (
    AcquisitionMode,
    DistributionPolicy,
    PollingConfig,
    PollResult,
    RawMessageInput,
    SchedulerConstraints,
    SourceDefinition,
    SourceKind,
)

SOURCES = {
    "the_information_massive": (
        "The Information",
        "theinformation.com",
        "https://www.theinformation.com/feed",
    ),
    "financial_times_massive": (
        "Financial Times",
        "ft.com",
        "https://www.ft.com/news-feed?format=rss",
    ),
}
SUBSCRIBER_FEED = "https://www.theinformation.com/subscriber_feed"


def initial_sources():
    return [
        SourceDefinition(
            source_id=sid,
            display_name=name,
            kind=SourceKind.API,
            adapter_ref="builtin:newswire_massive@1",
            acquisition_mode=AcquisitionMode.MASSIVE_DISTRIBUTION,
            delivery_mode="production",
            enabled=False,
            entry_url=url,
            content_language="en",
            scheduler_group="massive." + sid,
            scheduler_constraints=SchedulerConstraints(
                max_concurrency=1, minimum_request_gap_seconds=1
            ),
            distribution_policy=DistributionPolicy(jev_enabled=False, require_complete_body=True),
            default_polling_config=PollingConfig(target_interval_seconds=20),
            default_parameters={
                "endpoints": [{"endpoint_id": "all", "url": url, "format": "rss"}],
                "feed_http_routes": ["direct"],
                "discovery_mode": "public_feed",
                "massive_regex_enabled": True,
            },
            parameter_schema={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "endpoints": {"type": "array", "minItems": 1, "maxItems": 1},
                    "feed_http_routes": {"type": "array", "items": {"enum": ["direct"]}},
                    "discovery_mode": {"enum": ["public_feed", "subscriber_feed"]},
                    "massive_regex_enabled": {"enum": [True]},
                },
            },
        )
        for sid, (name, domain, url) in SOURCES.items()
    ]


def canonical_url(sid, url):
    p = urlsplit(url)
    domain = SOURCES[sid][1]
    if (
        p.scheme != "https"
        or p.hostname not in {domain, "www." + domain}
        or p.username
        or p.password
    ):
        raise ValueError("publisher_article_host_invalid")
    if sid == "financial_times_massive":
        import re

        if not re.fullmatch(r"/content/[a-fA-F0-9-]{36}", p.path):
            raise ValueError("ft_article_identity_invalid")
    elif not p.path.startswith(("/articles/", "/briefings/")):
        raise ValueError("information_article_identity_invalid")
    return urlunsplit(("https", "www." + domain, p.path.rstrip("/"), "", ""))


def ft_non_article_kind(parts):
    """Known publisher content families; unknown aliases remain partial errors."""
    if parts.scheme == 'https' and parts.hostname in {'www.youtube.com', 'youtube.com', 'youtu.be'}:
        video_id = (parse_qs(parts.query).get('v', [''])[0].split('?', 1)[0]
                    if parts.path == '/watch' else parts.path.strip('/')
                    if parts.hostname == 'youtu.be' else '')
        if re.fullmatch(r'[A-Za-z0-9_-]{11}', video_id):
            return 'external_video'
    if parts.scheme != 'https' or parts.hostname not in {'www.ft.com', 'ft.com'}:
        return None
    path = parts.path.rstrip('/')
    if path.startswith('/reports/'):
        return 'report_collection'
    if re.fullmatch(r'/video/[a-fA-F0-9-]{36}', path):
        return 'video'
    if re.fullmatch(r'/year-in-a-word-20[0-9]{2}', path):
        return 'editorial_package'
    if path == '/ft-seasonal-appeal':
        return 'campaign_landing'
    return None


def parse_feed(sid, raw, now, *, authenticated=False, diagnostics=None):
    root = ET.fromstring(raw)
    if root.tag.rsplit("}", 1)[-1] not in {"rss", "feed", "RDF"}:
        raise ValueError("publisher_not_a_feed")
    items = [*root.findall(".//item"), *root.findall(".//{*}entry")]
    if not items:
        raise ValueError("publisher_feed_empty_or_changed")
    rows = {}
    for node in items:
        title = _xml_child_text(node, {"title"})
        link = _feed_link(node)
        if not title or not link:
            continue
        parts = urlsplit(link)
        non_article_kind = ft_non_article_kind(parts) if sid == 'financial_times_massive' else None
        if non_article_kind:
            if diagnostics is not None:
                diagnostics.setdefault('non_article_entries', []).append({
                    'url':urlunsplit(('https',parts.hostname,parts.path,
                                     parts.query if non_article_kind == 'external_video' else '', '')),
                    'kind':non_article_kind})
            continue
        try:
            url = canonical_url(sid, link)
        except ValueError as exc:
            if diagnostics is None or sid != 'financial_times_massive':
                raise
            # Retain valid articles and an explicit partial failure. Do not turn
            # an unfamiliar article shape into a silent non-article exclusion.
            diagnostics.setdefault('invalid_entries', []).append({
                'url': urlunsplit((parts.scheme, parts.hostname or '', parts.path, '', '')),
                'reason': str(exc),
            })
            continue
        published, basis = _feed_time(
            _xml_child_text(node, {"published", "pubDate"}), language="en", now=now
        )
        # Missing publication is retained as UNKNOWN, never silently relabeled exact.
        identifier = _xml_child_text(node, {"id", "guid"}) or url
        content_node = next(
            (c for c in node if c.tag.rsplit("}", 1)[-1] in {"content", "encoded"}), None
        )
        full = (
            "".join(ET.tostring(c, encoding="unicode") for c in content_node)
            if content_node is not None and len(content_node)
            else _xml_child_text(node, {"content", "encoded"}) or ""
        )
        summary = _xml_child_text(node, {"summary", "description"}) or (
            full if sid == "the_information_massive" else ""
        )
        summary = (
            " ".join(html.fromstring("<div>" + summary + "</div>").text_content().split())
            if summary
            else None
        )
        payload = {
            "guid": identifier,
            "feed_reported_published_at": _xml_child_text(node, {"published", "pubDate"}),
            "updated_at": _xml_child_text(node, {"updated"}),
            "feed_content_sha256": hashlib.sha256(full.encode()).hexdigest()
            if authenticated
            else None,
        }
        if authenticated:
            if sid != "the_information_massive":
                raise ValueError("unsupported_authenticated_feed")
            payload.update(
                authenticated_subscriber_feed=True, feed_html=full, feed_url=SUBSCRIBER_FEED
            )
        m = RawMessageInput(
            title=title,
            url=url,
            source=SOURCES[sid][0],
            source_item_key=str(identifier),
            external_id=str(identifier),
            published_at=published,
            publication_time_basis=basis,
            summary=summary,
            raw_payload=payload,
            metadata={
                "provider": "premium_publisher_feed",
                "language": "en",
                "identity_evidence": {"id_kind": "stable_article", "url_kind": "article"},
            },
        )
        rows[url] = m
    if not rows:
        raise ValueError("publisher_feed_has_no_articles")
    return list(rows.values())


def subscriber_headers():
    # Credentials stay out of source definitions, checkpoints, URLs and logs.
    path = os.environ.get("DOXAGENT_THE_INFORMATION_RSS_AUTH_FILE")
    if not path:
        raise ValueError("SUBSCRIBER_FEED_CREDENTIALS_MISSING")
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not value.get("username") or not value.get("password"):
        raise ValueError("SUBSCRIBER_FEED_CREDENTIALS_INCOMPLETE")
    raw = (value["username"] + ":" + value["password"]).encode()
    return {"Authorization": "Basic " + base64.b64encode(raw).decode()}


async def poll(adapter, context):
    sid = context.source.source_id
    cp = dict(context.checkpoint or {})
    mode = context.source.default_parameters.get("discovery_mode", "public_feed")
    subscribed = mode == "subscriber_feed"
    if subscribed and sid != "the_information_massive":
        raise ValueError("unsupported_subscriber_feed")
    url = SUBSCRIBER_FEED if subscribed else SOURCES[sid][2]
    headers = subscriber_headers() if subscribed else {}
    baseline = bool(cp.get("digest"))
    if baseline and not context.force_refresh:
        headers.update(
            {
                k: cp[v]
                for k, v in [("If-None-Match", "etag"), ("If-Modified-Since", "modified")]
                if cp.get(v)
            }
        )
    response, route = await adapter.listing_request(
        context, url, {"method": "GET", "routes": ["direct"]}, headers
    )
    from .poll_trace import REQUESTS

    ids = [
        r["physical_request_id"]
        for r in (REQUESTS.get() or [])
        if r.get("request_key") == hashlib.sha256(("GET:" + url).encode()).hexdigest()
        and r.get("proof_basis") == "TRANSPORT_SEND"
        and r.get("response_received_at")
        and r.get("status_code") in {200, 304}
        and not r.get("error_type")
    ]
    meta = {
        "method": "subscriber_rss_http" if subscribed else "public_feed_http",
        "endpoint": "all",
        "route": route,
        "status": response.status_code,
        "cache": {
            k: v
            for k, v in response.headers.items()
            if k in {"age", "date", "cache-control", "etag", "last-modified"}
        },
        "coverage": "bounded_feed_snapshot",
        "validated_request_ids": ids,
    }
    if response.status_code == 304:
        if not baseline:
            raise ValueError("publisher_304_without_baseline")
        return PollResult(
            messages=[],
            next_checkpoint=cp,
            window_done=True,
            window_coverage="PARTIAL",
            acquisition_metadata=meta,
        )
    response.raise_for_status()
    parsed_diagnostics = {}
    rows = await asyncio.to_thread(
        parse_feed,
        sid,
        response.text,
        context.requested_at,
        authenticated=subscribed,
        diagnostics=parsed_diagnostics,
    )
    meta.update(parsed_diagnostics)
    from .schema import canonical_json

    seen = {}
    delta = []
    old = cp.get("seen", {})
    for row in rows:
        sig = hashlib.sha256(
            canonical_json(
                [
                    row.title,
                    row.summary,
                    row.published_at.isoformat() if row.publication_time_basis == "EXACT" else None,
                    row.raw_payload.get("updated_at"),
                    row.raw_payload.get("feed_content_sha256"),
                ]
            ).encode()
        ).hexdigest()
        key = row.source_item_key
        seen[key] = sig
        if context.force_refresh or old.get(key) != sig:
            delta.append(row)
    meta.update(
        feed_items=len(rows),
        delta_items=len(delta),
        window_overflow_risk=bool(old and not set(old) & set(seen)),
    )
    cp.update(
        digest=hashlib.sha256(response.content).hexdigest(),
        seen=seen,
        etag=response.headers.get("etag"),
        modified=response.headers.get("last-modified"),
    )
    failures = []
    if parsed_diagnostics.get('invalid_entries'):
        from .schema import AcquisitionFailure
        failures.append(AcquisitionFailure(source_id=sid, binding_id='shared:'+sid, ticker='*',
            error_code='PUBLISHER_FEED_ENTRY_INVALID', error_message='Feed contains unsupported article identities',
            raw_hash=cp['digest'], original_payload=parsed_diagnostics))
        # Re-read the unresolved item next cycle instead of hiding it behind 304.
        cp.update(etag=None, modified=None)
    return PollResult(
        messages=delta,
        failures=failures,
        next_checkpoint=cp,
        window_done=not failures,
        window_coverage="PARTIAL",
        acquisition_metadata=meta,
    )


def native_subscriber_article(message):
    from doxagent.content_enrichment.quality import choose_candidate, inspect_html

    payload = message.raw_payload
    if (
        message.metadata.get("provider") != "premium_publisher_feed"
        or not payload.get("authenticated_subscriber_feed")
        or payload.get("feed_url") != SUBSCRIBER_FEED
    ):
        return None
    try:
        canonical_url("the_information_massive", message.url)
    except ValueError:
        return None
    raw = payload.get("feed_html")
    if not raw or hashlib.sha256(raw.encode()).hexdigest() != payload.get("feed_content_sha256"):
        return None
    page = (
        '<html><head><link rel="canonical" href="'
        + escape(message.url, quote=True)
        + '"></head><body><article><h1>'
        + escape(message.title or "")
        + "</h1>"
        + raw
        + "</article></body></html>"
    )
    info = inspect_html(page, message.url, message.title)
    candidate, _, _ = choose_candidate(info, message.title)
    return replace(candidate, method="native_subscriber_feed") if candidate else None


async def public_body(http, record):
    from doxagent.content_enrichment.quality import choose_candidate, inspect_html
    from doxagent.monitoring.media_enrichment import MediaExtractionResult

    from .technology_sources import TechnologySource

    sid = record.source_id
    canonical_url(sid, record.url)
    capture = await http.fetch(
        record.url, TechnologySource(sid, SOURCES[sid][0], SOURCES[sid][1], (), ())
    )
    if capture.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=capture.status,
            reason="publisher_http_" + str(capture.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    info = await asyncio.to_thread(inspect_html, capture.text, record.url, record.title)
    # Anonymous HTTP cannot establish entitlement to a declared paid article.
    if info.subscription_article:
        return MediaExtractionResult(
            record=record,
            http_status=200,
            reason="subscription_required",
            diagnostics={"outcome": "PARTIAL"},
        )
    candidate, outcome, reason = choose_candidate(info, record.title)
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        final_url=capture.url,
        http_status=200,
        reason=None if candidate else reason,
        extraction_method="premium_public_http",
        diagnostics={"outcome": outcome},
    )
