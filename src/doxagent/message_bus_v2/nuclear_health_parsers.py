"""Exact requested sections; document selectors and date precision stay explicit."""

import json
import re
from datetime import datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from dateutil.parser import parse as dateparse
from lxml import html

from .nuclear_health_sources import SOURCES
from .technology_sources import article


def text(n):
    return " ".join(" ".join(n.itertext()).split())


def day(value):
    return dateparse(value).date().isoformat()


def nearby_date(node):
    for parent in [node, *list(node.iterancestors())[:4]]:
        links = {
            urljoin("https://publisher.invalid", a.get("href"))
            for a in parent.xpath(".//a[@href]")
            if re.search(r"/(?:news|newsroom|updates)/[^/]+", a.get("href"))
        }
        if len(links) > 1:
            break
        times = parent.xpath(".//time/@datetime")
        if times:
            return times[0][:10] if times[0][11:19] == "00:00:00" else times[0]
        match = re.search(r"\b[A-Z][a-z]{2,8}\.?\s+\d{1,2},\s+20\d{2}\b", text(parent))
        if match:
            return day(match[0])
    return None


def parse_listing(recipe, spec, raw, now):
    from .biopharma_sources import SOURCES as BIO

    spec = SOURCES.get(spec.source_id) or BIO[spec.source_id]
    rows = {}

    def add(link, title, stamp=None, summary=None, **payload):
        link = urljoin(recipe.feed, link)
        m = article(spec, link, title, stamp, now, summary=summary, payload=payload)
        if not m or not title:
            return
        if (
            spec.source_id == "cms_medicare_coverage"
            or recipe.parser == "nh_khnp"
            or recipe.parser == "nh_mrna"
        ):
            m.url = link
            m.external_id = link
            m.source_item_key = link
        m.metadata.update(provider="nuclear_health_public", listing_url=recipe.url)
        if payload.get("publisher_time_kind"):
            m.metadata["publisher_time_kind"] = payload["publisher_time_kind"]
        old = rows.get(m.url)
        if old is None or old.publication_time_basis == "UNKNOWN_FIRST_SEEN":
            rows[m.url] = m

    p = recipe.parser
    if p == "nh_wp":
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("public_wordpress_contract_changed")
        for r in data:
            add(
                r["link"],
                r["title"]["rendered"],
                r["date_gmt"] + "Z",
                r.get("excerpt", {}).get("rendered"),
                native_article_url=r["link"],
                native_field="content.rendered",
                updated_at=r.get("modified_gmt"),
                publisher_article_id=str(r["id"]),
            )
    elif p == "nh_fierce":
        for r in json.loads(raw)["data"]:
            a = r["attributes"]
            if a.get("status") and not a.get("is_sponsored"):
                add(
                    a["path"]["alias"],
                    a["title"],
                    a["field_date_published"],
                    publisher_article_uuid=r["id"],
                    updated_at=a.get("changed"),
                    fierce_front_id="51701" if "fronts/51701" in recipe.url else "3991",
                )
    elif p == "nh_genome":
        data = json.loads(raw)
        if not isinstance(data.get("content_elements"), list):
            raise ValueError("genome_feed_contract_changed")
        for r in data["content_elements"]:
            if r.get("type") != "story":
                continue
            add(
                r.get("website_url") or r["canonical_url"],
                r["headlines"]["basic"],
                r.get("first_publish_date") or r["publish_date"],
                r.get("description", {}).get("basic"),
                publisher_article_id=r["_id"],
                publisher_access=r.get("content_restrictions", {}).get("content_code"),
                updated_at=r.get("last_updated_date"),
            )
    elif p == "nh_roche":
        data = json.loads(raw)
        if data.get("Items") == [] and data.get("Total") == 0:
            return []
        for r in data["Items"]:
            if r.get("Category", "").lower() != "media":
                continue
            add(
                "https://www.roche.com/media/releases/" + r["Slug"],
                r["Title"]["en"],
                r["ReleaseDateTime"],
            )
    elif p == "nh_mrna":
        for group in json.loads(raw)["results"]["news"]:
            if group.get("topicstring") != "MRNA":
                raise ValueError("moderna_widget_topic_mismatch")
            for r in group.get("newsitem", []):
                if any(
                    x in r["headline"]
                    for x in ["Global AI", "Tectonic Therapeutic", "Platform Biotech Models Draw"]
                ):
                    continue
                add(
                    "https://feeds.issuerdirect.com/news-release.html?"
                    + urlencode({"newsid": r["newsid"], "symbol": "MRNA"}),
                    r["headline"],
                    r["datetime"],
                    r.get("qmsummary"),
                    qm_story_id=str(r["newsid"]),
                )
    elif p == "nh_cms_coverage":
        data = json.loads(raw)
        keys = {"ncasCals", "ncds", "medcac", "ta", "mcdocs"}
        if set(data) != keys:
            raise ValueError("cms_coverage_report_contract_changed")
        links = {
            "NCD": ("ncd.aspx", "ncdid", "ncdver"),
            "NCA": ("nca.aspx", "ncaid", None),
            "CAL": ("cal.aspx", "calid", None),
            "MEDCAC": ("medcac-meeting.aspx", "medcacid", None),
            "TA": ("technology-assessments.aspx", "taid", None),
            "MCD": ("medicare-coverage-document.aspx", "mcdid", None),
        }
        for group in data.values():
            if group == "nodata":
                continue
            if not isinstance(group, list):
                raise ValueError("cms_coverage_document_list_changed")
            for r in group:
                path, key, version = links[r["docType"]]
                params = {
                    key: r["id"] if r["docType"] in {"MEDCAC", "TA", "MCD"} else r["internalId"]
                }
                if version:
                    params[version] = r["version"]
                add(
                    "https://www.cms.gov/medicare-coverage-database/view/"
                    + path
                    + "?"
                    + urlencode(params),
                    html.fromstring("<div>" + r["title"] + "</div>").text_content(),
                    day(r["lastUpdated"]),
                    r.get("whatsNew"),
                    document_type=r["docType"],
                    document_version=r.get("version"),
                    updated_at=r["lastUpdated"],
                    publisher_time_kind="document_updated",
                )
        return list(
            rows.values()
        )  # All five validated "nodata" fields are a legitimate empty report.
    else:
        d = html.fromstring(raw)
        if p == "nh_nucnet":
            for card in d.xpath('//article[contains(@class,"story-card")]'):
                names = card.xpath(".//h2/a|.//h3/a")
                dates = card.xpath(".//time/@datetime")
                if names and dates:
                    add(names[0].get("href"), text(names[0]), dates[0])
        elif p == "nh_yonhap":
            for card in d.xpath('//li[.//a[contains(@href,"/view/AKR")]]'):
                names = [a for a in card.xpath('.//a[contains(@href,"/view/AKR")]') if text(a)]
                dates = card.xpath('.//*[contains(@class,"txt-time")]/text()')
                if not names or not dates:
                    continue
                match = re.search(r"AKR(\d{8})", names[0].get("href"))
                clock = re.search(r"\d{2}:\d{2}", dates[0])
                if match and clock:
                    stamp = (
                        datetime.strptime(match[1] + " " + clock[0], "%Y%m%d %H:%M")
                        .replace(tzinfo=ZoneInfo("Asia/Seoul"))
                        .isoformat()
                    )
                    add(names[0].get("href"), text(names[0]), stamp)
        elif p == "nh_interfax":
            for heading in d.xpath("//h3"):
                names = heading.xpath("./a[@href]")
                dates = heading.getparent().xpath(".//time/@datetime")
                if names and dates and re.fullmatch(r"/[a-z-]+/\d+", names[0].get("href")):
                    stamp = (
                        datetime.fromisoformat(dates[0])
                        .replace(tzinfo=ZoneInfo("Europe/Moscow"))
                        .isoformat()
                    )
                    add(names[0].get("href"), text(names[0]), stamp)
        elif p == "nh_nir":
            for card in d.xpath('//article[contains(@class,"node--type-nir-news")]'):
                names = card.xpath(
                    './/*[contains(@class,"nir-widget--news--headline")]//a|.//a[contains(@href,"news-release-details")]'
                )
                dates = card.xpath('.//*[contains(@class,"nir-widget--news--date-time")]')
                if names and dates:
                    add(names[0].get("href"), text(names[0]), day(text(dates[0])))
        elif p in {"nh_oklo", "nh_radiant", "nh_antares"}:
            prefix = {"nh_oklo": "/newsroom/", "nh_radiant": "/news/", "nh_antares": "/updates/"}[p]
            for a in d.xpath("//a[@href]"):
                if not urlsplit(urljoin(recipe.feed, a.get("href"))).path.startswith(prefix):
                    continue
                names = a.xpath(".//h2|.//h3")
                title = text(names[0]) if names else text(a)
                if title in {"Read on", "Learn More"} or len(title) < 15:
                    continue
                stamp = nearby_date(a)
                if not names and stamp:
                    title = re.sub(r"^[A-Z][a-z]{2,8}\.?\s+\d{1,2},\s+20\d{2}\s*", "", title)
                add(a.get("href"), title, stamp)
        elif p == "nh_khnp":
            for card in d.xpath('//li[contains(concat(" ",@class," ")," p-media ")]'):
                names = card.xpath('.//a[contains(@href,"selectBbsNttView")]')
                dates = card.xpath(".//time")
                if names and dates:
                    u = urljoin(recipe.feed, names[0].get("href"))
                    q = parse_qs(urlsplit(u).query)
                    params = {k: q[k][0] for k in ["key", "bbsNo", "nttNo"]}
                    titles = card.xpath('.//*[contains(@class,"p-media__heading-text")]')
                    title = text(titles[0]) if titles else text(names[0]).split("Date :")[0].strip()
                    add(
                        urlunsplit(
                            ("https", urlsplit(u).netloc, urlsplit(u).path, urlencode(params), "")
                        ),
                        title,
                        day(text(dates[0])),
                    )
        elif p in {"nh_cms_news", "nh_medtech"}:
            cards = (
                d.xpath('//div[contains(concat(" ",@class," ")," views-row ")]')
                if p == "nh_cms_news"
                else d.xpath('//li[contains(concat(" ",@class," ")," feed__item ")]')
            )
            for card in cards:
                names = card.xpath(".//h3/a|.//h2/a")
                dates = card.xpath(".//time/@datetime")
                if not dates and p == "nh_medtech":
                    dates = [
                        v.strip()
                        for v in card.xpath('.//span[contains(@class,"secondary-label")]/text()')
                        if re.search(r"20\d{2}", v)
                    ]
                if names and dates:
                    add(
                        names[0].get("href"),
                        text(names[0]),
                        dates[0][:10] if p == "nh_cms_news" else day(dates[0]),
                    )
        elif p == "nh_gene":
            for row in d.xpath("//tr[td]"):
                cells = row.xpath("./td")
                names = row.xpath('.//a[contains(@href,"/media/press-releases/")]')
                if len(cells) > 1 and names:
                    try:
                        stamp = day(text(cells[0]))
                    except ValueError:
                        continue
                    add(names[0].get("href"), text(names[0]), stamp)
        elif p == "nh_fda_oncology":
            for row in d.xpath("//main//table//tr[td]"):
                cells = row.xpath("./td")
                names = cells[0].xpath(".//a[@href]")
                if len(cells) >= 3 and names:
                    add(names[0].get("href"), text(names[0]), day(text(cells[2])), text(cells[1]))
        elif p == "nh_fda_cdrh":
            for heading in d.xpath("//main//h2"):
                if not re.search(r"\d{4}", text(heading)):
                    continue
                stamp = day(text(heading))
                for node in heading.itersiblings():
                    if node.tag == "h2":
                        break
                    for a in node.xpath(".//li/a[@href]"):
                        add(a.get("href"), text(a), stamp, cdrh_resource_notice=True)
    if not rows:
        raise ValueError("nuclear_health_listing_empty_or_changed:" + p)
    return list(rows.values())
