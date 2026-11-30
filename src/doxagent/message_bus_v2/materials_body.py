"""SMM public API completeness, with normal persistent Site Access for login-gated text."""

import asyncio
import json
from dataclasses import replace
from html import escape
from urllib.parse import urlencode
from doxagent.content_enrichment.quality import inspect_html, choose_candidate, title_match
from doxagent.monitoring.media_enrichment import MediaExtractionResult
from .materials_sources import SMM_API


async def nist_body(http, spec, job, record):
    from lxml import html
    from urllib.parse import urljoin
    from types import SimpleNamespace

    c = await http.fetch(record.url, spec)
    if c.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="nist_http_" + str(c.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    doc = html.fromstring(c.text)
    links = doc.xpath(
        '//section[contains(@class,"nist-page__content")]//a[starts-with(@href,"/document/")][contains(string(..),"PDF version")]/@href'
    )
    if links:
        from .securities_body import documents_body

        message = job.message.model_copy(
            update={
                "raw_payload": {
                    **job.message.raw_payload,
                    "attachment_urls": [urljoin(record.url, u) for u in links],
                }
            }
        )
        return await documents_body(http, spec, SimpleNamespace(message=message), record, capture=c)
    info = await asyncio.to_thread(inspect_html, c.text, record.url, job.message.title)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        final_url=c.url,
        http_status=c.status,
        extraction_method="nist_public_html",
        reason=None if candidate else reason,
        diagnostics={"outcome": outcome},
    )


async def smm_body(reader, spec, job, record):
    identity = job.message.raw_payload.get("publisher_article_id")
    if not identity or not spec.accepts(record.url):
        raise ValueError("smm_body_identity_missing")
    c = await reader.http.fetch(SMM_API + "/news_info?" + urlencode({"news_id": identity}), spec)
    raw = None
    method = "smm_public_news_api"
    if c.status == 200:
        data = json.loads(c.text)
        if data.get("code") == 100000:
            row = data["data"]["news_info"]
            if row.get("news_id") != identity or not title_match(
                row.get("title_en") or row.get("title"), job.message.title
            ):
                raise ValueError("smm_body_identity_mismatch")
            content = row.get("content")
            # Native NewsFlash type 94 stores the complete short notice in profile.
            # An ordinary article's profile remains a summary and is never FULL.
            if not content and str(row.get("news_type_ids")) == "94" and row.get("profile"):
                content = "<p>" + escape(row["profile"]) + "</p>"
            if row.get("is_login_visible") is False and content:
                raw = (
                    '<html><head><link rel="canonical" href="'
                    + escape(record.url, quote=True)
                    + '"></head><body><article><h1>'
                    + escape(row.get("title_en") or row["title"])
                    + "</h1>"
                    + content
                    + "</article></body></html>"
                )
    if raw is None:
        # Site Access owns cookies, authentication, human maintenance and identity.
        # No login state is read or stored by the collector or the API parser.
        try:
            c = await reader.http.fetch(record.url, replace(spec, transport="browser"))
        except Exception as exc:
            return MediaExtractionResult(
                record=record,
                reason="smm_login_or_subscription_required:" + str(exc)[:100],
                diagnostics={
                    "outcome": "UNAVAILABLE",
                    "access_reason": "login_or_subscription_required",
                },
            )
        raw = c.text
        method = "smm_authorized_browser"
    info = await asyncio.to_thread(inspect_html, raw, record.url, job.message.title)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        final_url=record.url,
        http_status=c.status,
        extraction_method=method,
        reason=None if candidate else reason,
        diagnostics={"outcome": outcome, "body_source": method, "publisher_article_id": identity},
    )
