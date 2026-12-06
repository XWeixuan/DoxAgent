"""Render the official Anduril article's public SSG body, not its search-index excerpt."""

import asyncio
import json
from dataclasses import replace
from html import escape
from urllib.parse import urljoin

from lxml import html

from doxagent.content_enrichment.quality import choose_candidate, inspect_html, title_match
from doxagent.monitoring.media_enrichment import FetchAttempt, MediaExtractionResult

from .securities_body import portable_html


def inspect_stellantis(raw, url, title, **kwargs):
    """AEM editor components form the release; its separate About block is boilerplate."""
    doc = html.fromstring(raw)
    scopes = doc.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," editor ")]')
    scopes = [
        n for n in scopes if not " ".join(n.text_content().split()).startswith("About Stellantis")
    ]
    heads = doc.xpath("//h1")
    if not scopes or not heads:
        return inspect_html(raw, url, title, **kwargs)
    metadata = "".join(
        html.tostring(n, encoding="unicode")
        for n in doc.xpath('//link[@rel="canonical"]|//script[@type="application/ld+json"]')
    )
    article = (
        "<html><head>"
        + metadata
        + "</head><body><article>"
        + html.tostring(heads[0], encoding="unicode")
        + "".join(html.tostring(n, encoding="unicode") for n in scopes)
        + "</article></body></html>"
    )
    info = inspect_html(article, url, title)
    if info.canonical.rstrip("/") == url.rstrip("/") and title_match(info.headline, title):
        info.candidates = [
            replace(c, complete=True) if c.method == "article_dom" else c for c in info.candidates
        ]
    return info


async def anduril_body(http, spec, job, record):
    capture = await http.fetch(record.url, spec)
    if capture.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=capture.status,
            final_url=capture.url,
            reason="anduril_http_" + str(capture.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    doc = html.fromstring(capture.text)
    nodes = doc.xpath('//script[@type="application/json" and @id="ssgContent"]/text()')
    if not nodes:
        raise ValueError("anduril_article_ssg_missing")
    data = json.loads(nodes[0])
    canonical = urljoin("https://www.anduril.com/", data.get("path", ""))
    if (
        data.get("_type") != "article"
        or canonical.rstrip("/") != record.url.rstrip("/")
        or data.get("_id") != job.message.raw_payload.get("publisher_article_id")
    ):
        raise ValueError("anduril_article_identity_mismatch")
    parts = []
    for section in data.get("slices", []):
        if section.get("hideSlice"):
            continue
        if section.get("_type") != "oneColumnRichText":
            raise ValueError("anduril_article_body_layout_changed")
        parts.append(portable_html(section.get("content")))
    if not parts:
        raise ValueError("anduril_article_body_empty")
    # Preserve actual access/identity schema, including any paid-content flags.
    schema = "".join(
        html.tostring(n, encoding="unicode")
        for n in doc.xpath('//script[@type="application/ld+json"]')
    )
    raw = (
        '<html><head><link rel="canonical" href="'
        + escape(canonical)
        + '">'
        + schema
        + "</head><body><article><h1>"
        + escape(data["title"])
        + "</h1>"
        + "".join(parts)
        + "</article></body></html>"
    )
    info = await asyncio.to_thread(inspect_html, raw, record.url, job.message.title)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        http_status=200,
        final_url=capture.url,
        content=candidate.text if candidate else None,
        extraction_method="anduril_public_ssg",
        reason=None if candidate else reason,
        attempts=[
            FetchAttempt(
                "direct",
                record.url,
                status_code=200,
                request_started_at=getattr(capture, "request_started_at", None),
            )
        ],
        diagnostics={
            "outcome": outcome,
            "body_source": "anduril_public_ssg",
            "publisher_published_at": None
            if len(data.get("date", "")) == 10
            else info.publisher_published_at,
            "candidate_summary": [candidate.summary()] if candidate else [],
        },
    )
