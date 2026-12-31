"""The actual read-only Issuer Direct requests embedded by AST SpaceMobile IR."""

import asyncio
import json
from datetime import UTC, datetime
from html import escape
from urllib.parse import parse_qs, urlencode, urlsplit

from doxagent.content_enrichment.quality import choose_candidate, inspect_html, title_match
from doxagent.monitoring.media_enrichment import MediaExtractionResult

ORIGIN = {"Origin": "https://feeds.issuerdirect.com", "Referer": "https://feeds.issuerdirect.com/"}
API = "https://www.accessnewswire.com/qm/data/"
LIST = (
    API
    + "getHeadlines.json?"
    + urlencode(
        {
            "topics": "ASTS",
            "excludeTopics": "NONCOMPANY",
            "noSrc": "qmr",
            "src": "pzo,bayaw,prn,bwi,TheNewsWire,nfil,actw,irw,acn,cnw,nwd,glpr,nwmw",
            "summary": "true",
            "thumbnailurl": "false",
            "summLen": 300,
            "limit": 50,
        }
    )
)
EXCLUDED = (
    "law offices of",
    "shareholder alert",
    "shareholder notice",
    "lawsuit",
    "class action",
    "investor alert",
    "securities fraud",
    "faruqi",
    "pomerantz",
    "new arms race",
    "speed superiority",
    "national defense strategy ignites",
)


def rows(raw, *, custom=False):
    result = []
    if custom:
        for item in json.loads(raw):
            if item.get("topic") == "ASTS" and item.get("permalink"):
                result.append(
                    (
                        item["headline"],
                        item["permalink"],
                        datetime.fromtimestamp(int(item["datetime"]), UTC).isoformat(),
                        True,
                        "",
                        "",
                        {"guid": str(item["newsid"]), "asts_custom": True},
                    )
                )
        return result
    for group in json.loads(raw)["results"]["news"]:
        if group.get("topicstring") != "ASTS":
            raise ValueError("asts_ir_ticker_identity_mismatch")
        for item in group.get("newsitem", []):
            title = item["headline"]
            if any(term in title.lower() for term in EXCLUDED):
                continue
            sid = str(item["newsid"])
            result.append(
                (
                    title,
                    "https://feeds.issuerdirect.com/news-release.html?"
                    + urlencode({"newsid": sid, "symbol": "ASTS"}),
                    item["datetime"],
                    True,
                    "",
                    "",
                    {"guid": sid, "qm_source": item.get("qmsource")},
                )
            )
    if not result:
        raise ValueError("asts_ir_list_empty_or_changed")
    return result


async def body(reader, spec, job, record):
    if job.message.raw_payload.get("asts_custom"):
        c = await reader.http.fetch(spec, url=record.url)
        info = await asyncio.to_thread(inspect_html, c.body, record.url, job.message.title)
        candidate, outcome, reason = choose_candidate(info, job.message.title)
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            final_url=c.url,
            content=candidate.text if candidate and c.status == 200 else None,
            reason=None if candidate and c.status == 200 else reason,
            extraction_method="asts_custom_official_release",
            diagnostics={"outcome": outcome},
        )
    sid = parse_qs(urlsplit(record.url).query).get("newsid", [None])[0]
    if not sid or sid != str(job.message.raw_payload.get("guid")):
        raise ValueError("asts_ir_body_identity_mismatch")
    c = await reader.http.fetch(
        spec,
        url=API + "getStory.json?" + urlencode({"storyId": sid, "newslang": "en"}),
        headers=ORIGIN,
    )
    if c.status != 200:
        return MediaExtractionResult(
            record=record,
            http_status=c.status,
            reason="asts_ir_story_http_" + str(c.status),
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    data = json.loads(c.body)["qmcistory"]["qmnews"]["qmstory"]
    if not title_match(data["qmheadline"], job.message.title) or "ASTS" not in data.get(
        "qmtopics", {}
    ).get("qmsymbol", []):
        raise ValueError("asts_ir_story_mismatch")
    raw = data["qmtext"]
    # The official widget uses these company-PR identity markers, not just its ticker tag.
    if not any(t in raw.lower() for t in ("investors@ast-science.com", "source ast spacemobile")):
        return MediaExtractionResult(
            record=record,
            http_status=200,
            reason="asts_ir_not_company_release",
            diagnostics={"outcome": "UNAVAILABLE"},
        )
    page = "<article><h1>" + escape(job.message.title) + "</h1>" + raw + "</article>"
    info = await asyncio.to_thread(inspect_html, page, record.url, job.message.title, ir_release=True)
    candidate, outcome, reason = choose_candidate(info, job.message.title)
    return MediaExtractionResult(
        record=record,
        content=candidate.text if candidate else None,
        http_status=200,
        final_url=record.url,
        reason=None if candidate else reason,
        extraction_method="asts_official_widget_story",
        diagnostics={
            "outcome": outcome,
            "body_source": "official_issuerdirect_quotemedia",
            "publisher_published_at": data.get("datetime"),
        },
    )
