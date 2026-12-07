"""Quality-gated official native bodies and SSC document releases."""

import asyncio
import json
from datetime import datetime
from html import escape
from urllib.parse import urlsplit

from lxml import html

from doxagent.content_enrichment.quality import (
    Inspection,
    choose_candidate,
    inspect_html,
    title_match,
)
from doxagent.monitoring.media_enrichment import MediaExtractionResult


async def native_body(job, record):
    payload = job.message.raw_payload
    raw = (
        '<html><head><link rel="canonical" href="'
        + escape(record.url, quote=True)
        + '"></head><body><article><h1>'
    )
    raw += escape(job.message.title) + "</h1>" + payload["native_html"] + "</article></body></html>"
    info = await asyncio.to_thread(inspect_html, raw, record.url, job.message.title)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        final_url=record.url,
        extraction_method="publisher_native_http",
        reason=None if candidate else reason,
        diagnostics={
            "outcome": outcome,
            "body_source": "publisher_native_http",
            "candidate_summary": [candidate.summary()] if candidate else [],
        },
    )


def is_document(spec, url):
    path = urlsplit(url).path.lower()
    return spec.source_id == "ssc_newsroom" and (path.endswith(".pdf") or path == "/linkclick.aspx")


def inspect_nsf(raw, url, title, **kwargs):
    from .hims_body import scoped

    # The Cookie Notice "Read more" control is outside the complete article.
    return scoped(raw, url, title, ["entry-content"], **kwargs)


def inspect_northrop(raw, url, title, **kwargs):
    doc = html.fromstring(raw)
    payload = doc.xpath('//script[@id="__NEXT_DATA__"]/text()')
    if not payload:
        return Inspection(page_kind="unknown", access_reason="northrop_article_model_missing")
    route = json.loads(payload[0])["props"]["pageProps"]["layoutData"]["sitecore"]["route"]
    fields = route["fields"]
    headline = fields.get("Headline", {}).get("value", "")
    body = fields.get("Body Content", {}).get("value", "")
    bottom = fields.get("Body Content Bottom", {}).get("value", "")
    if not title_match(headline, title) or not body:
        return Inspection(page_kind="unknown", access_reason="northrop_article_identity_mismatch")
    content = html.fromstring("<div>" + body + bottom + "</div>")
    for node in content.xpath('.//*[contains(@class,"telerik_paste_container")]'):
        node.getparent().remove(node)  # Invisible editor paste buffer duplicates real text.
    dates = fields.get("Published Date", {}).get("value", "")
    scoped = (
        '<html><head><link rel="canonical" href="' + escape(url, quote=True) + '">'
        '<meta property="article:published_time" content="' + escape(dates, quote=True) + '">'
        "</head><body><article><h1>"
        + escape(headline)
        + "</h1>"
        + html.tostring(content, encoding="unicode")
        + "</article></body></html>"
    )
    info = inspect_html(scoped, url, title, **kwargs)
    if dates:
        stamp = datetime.fromisoformat(dates.replace("Z", "+00:00"))
        if stamp.tzinfo is not None:
            info.publisher_published_at = stamp.isoformat()
    return info
