"""No paywall previews qualify as FULL; public native bodies retain full detail."""

import asyncio
import json
from html import escape

from lxml import html

from doxagent.content_enrichment.quality import (
    choose_candidate,
    inspect_html,
    title_match,
)
from doxagent.monitoring.media_enrichment import MediaExtractionResult


async def wordpress_body(http, spec, job, record):
    from urllib.parse import urlsplit

    article_id = job.message.raw_payload["publisher_article_id"]
    host = urlsplit(record.url).netloc
    post_type = "news_item" if spec.source_id == "tem_customer_news" else "posts"
    c = await http.fetch(
        "https://"
        + host
        + "/wp-json/wp/v2/"
        + post_type
        + "/"
        + article_id
        + "?_fields=id,link,title,content",
        spec,
    )
    if c.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="wordpress_article_http_" + str(c.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    data = json.loads(c.text)
    if str(data["id"]) != article_id or data["link"].rstrip("/") != record.url.rstrip("/"):
        raise ValueError("wordpress_article_identity_mismatch")
    if data["content"].get("protected", False):
        return MediaExtractionResult(
            record=record, reason="subscription_required", diagnostics={"outcome": "UNAVAILABLE"}
        )
    headline = html.fromstring("<div>" + data["title"]["rendered"] + "</div>").text_content()
    if not title_match(headline, job.message.title):
        raise ValueError("wordpress_article_title_mismatch")
    from .fly_body import native_body

    message = job.message.model_copy(
        update={
            "raw_payload": {
                **job.message.raw_payload,
                "native_article_url": record.url,
                "native_html": data["content"]["rendered"],
            }
        }
    )
    from types import SimpleNamespace

    return await native_body(SimpleNamespace(message=message), record)


async def moderna_body(http, spec, job, record):
    sid = job.message.raw_payload["qm_story_id"]
    from dataclasses import replace

    c = await http.fetch(
        "https://www.accessnewswire.com/qm/data/getStory.json?storyId=" + sid + "&newslang=en",
        replace(spec, domain="accessnewswire.com", transport="curl"),
        headers={
            "Origin": "https://feeds.issuerdirect.com",
            "Referer": "https://feeds.issuerdirect.com/",
        },
    )
    if c.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="moderna_story_http_" + str(c.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    story = json.loads(c.text)["qmcistory"]["qmnews"]["qmstory"]
    if not title_match(story["qmheadline"], job.message.title) or "MRNA" not in story.get(
        "qmtopics", {}
    ).get("qmsymbol", []):
        raise ValueError("moderna_story_identity_mismatch")
    raw = "<article><h1>" + escape(job.message.title) + "</h1>" + story["qmtext"] + "</article>"
    info = await asyncio.to_thread(inspect_html, raw, record.url, job.message.title)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        final_url=record.url,
        extraction_method="official_issuerdirect_story",
        reason=None if candidate else reason,
        diagnostics={
            "outcome": outcome,
            "publisher_published_at": story.get("datetime"),
            "body_source": "official_modernatx_widget",
        },
    )


def inspect_nuclear_health(spec, raw, url, title, **kwargs):
    if spec.source_id == "cms_medicare_coverage":
        doc = html.fromstring(raw)
        sections = doc.xpath('//div[contains(concat(" ",@class," ")," document-view-section ")]')
        heads = doc.xpath("//h1")
        if sections and heads and title_match(heads[0].text_content(), title):
            raw = (
                "<article>"
                + html.tostring(heads[0], encoding="unicode")
                + "".join(html.tostring(n, encoding="unicode") for n in sections)
                + "</article>"
            )
    info = inspect_html(raw, url, title, **kwargs)
    # Neither a long client-paywall payload nor a registration preview proves entitlement.
    if spec.source_id == "nucnet_news" and html.fromstring(raw).xpath(
        '//*[contains(concat(" ",@class," ")," paywall-box ")]'
    ):
        info.subscription_article = True
    if spec.source_id in {"genomeweb_news", "nucnet_news"} and info.subscription_article:
        info.access_reason = "subscription_required"
    return info
