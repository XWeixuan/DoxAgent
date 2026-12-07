"""Ticker-owned FCC query units and complete official filing metadata."""

import json
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from lxml import html

from .fintech_extract import walk
from .schema import canonical_json, sha256_text
from .technology_sources import article


def query_value(recipe):
    return parse_qs(recipe.feed.partition("#")[2])["query"][0]


def public_summary(data, number):
    """Keep published record fields, never session tokens, templates or UI scripts."""
    found = []
    for node in walk(data):
        if node.get("found") is True and isinstance(node.get("summary"), dict):
            summary = node["summary"]
            identifiers = [v.get("display_value") for v in summary.values() if isinstance(v, dict)]
            if number in identifiers:
                found.append(summary)
    if len(found) != 1:
        raise ValueError("fcc_icfs_public_summary_identity_missing")
    return found[0]


def parse_listing(recipe, spec, raw, now):
    rows = []
    if recipe.parser == "space_fcc_ecfs":
        data = json.loads(raw)
        if not isinstance(data.get("filing"), list):
            raise ValueError("fcc_ecfs_contract_changed")
        for item in data["filing"]:
            if item.get("viewingstatus", {}).get("description") not in {None, "Unrestricted"}:
                continue
            sid = str(item["id_submission"])
            parties = ", ".join(p["name"] for p in item.get("filers", []))
            dockets = ", ".join(p["name"] for p in item.get("proceedings", []))
            kind = item["submissiontype"]["description"]
            title = f"FCC ECFS: {parties} — {kind} — {dockets}"
            url = "https://www.fcc.gov/ecfs/document/" + sid + "/1"
            m = article(
                spec,
                url,
                title,
                item.get("date_disseminated"),
                now,
                payload={
                    "fcc_system": "ECFS",
                    "fcc_record": item,
                    "guid": "ecfs:" + sid,
                    "content_hash": sha256_text(canonical_json(item)),
                },
            )
            if m:
                rows.append(m)
    elif recipe.parser == "space_fcc_icfs":
        data = json.loads(raw)
        if not isinstance(data.get("fcc_rows"), list):
            raise ValueError("fcc_icfs_search_contract_changed")
        records = []
        for row in data["fcc_rows"]:
            fields = {
                k: {"label": v.get("label", k), "display_value": v.get("display_value")}
                for k, v in row.items()
                if isinstance(v, dict) and v.get("isFieldReadable") and k != "sys_updated_on"
            }
            number = fields.get("number", {}).get("display_value")
            if not number or "status" not in fields:
                raise ValueError("fcc_icfs_status_identity_missing")
            records.append(
                (
                    number,
                    "ibfs_application_summary",
                    fields,
                    row.get("sys_updated_on", {}).get("value"),
                )
            )
        if data.get("license_summary"):
            fields = data["license_summary"]
            number = fields["number"]["display_value"]
            records.append((number, "ibfs_callsign_summary", fields, None))
        seen = set()
        for number, page, fields, modified in records:
            if number in seen:
                continue  # Native table is newest-first; retain its latest state.
            seen.add(number)
            action = fields.get("last_action", {}).get("display_value")
            status = fields.get("status", {}).get("display_value")
            title = "FCC ICFS: " + number + " — " + str(action or status or "Licensing record")
            url = "https://fccprod.servicenowservices.com/icfs?" + urlencode(
                {"id": page, "number": number}
            )
            m = article(
                spec,
                url,
                title,
                None,
                now,
                payload={
                    "fcc_system": "ICFS",
                    "fcc_record": {"public_summary": fields},
                    "guid": "icfs:" + number,
                    "content_hash": sha256_text(canonical_json(fields)),
                    "publisher_record_updated_at": modified,
                },
            )
            if m:
                m.url = url
                m.external_id = m.source_item_key = "icfs:" + number
                rows.append(m)
    else:
        d = html.fromstring(raw)
        criteria = d.xpath('//span[contains(@class,"search-criterion")][span[contains(@class,"search-criterion-caption") and normalize-space()="Full Text Search:"]]/span[contains(@class,"search-criterion-data")]/text()')
        if [" ".join(v.split()).casefold() for v in criteria] != [" ".join(query_value(recipe).split()).casefold()]:
            raise ValueError("fcc_edocs_query_not_applied")
        for card in d.xpath('//article[contains(concat(" ",normalize-space(@class)," ")," edoc--search-result ")]'):
            links = card.xpath('.//div[@class="edoc-title"]//a[starts-with(@href,"/document/")]')
            if not links:
                raise ValueError("fcc_edocs_title_missing")
            documents = card.xpath('.//a[contains(@href,"docs.fcc.gov/public/attachments/")]/@href')
            # FCC offers the same document as Word/PDF/text. Download one format
            # per document, preferring its complete PDF over duplicate copies.
            attachments = {}
            for document in documents:
                key = urlsplit(document).path.rsplit(".", 1)[0]
                if key not in attachments or document.lower().endswith(".pdf"):
                    attachments[key] = document
            dates = card.xpath('.//div[span[normalize-space()="Released:"]]//time/@datetime')
            m = article(
                spec,
                urljoin(recipe.url, links[0].get("href")),
                " ".join(links[0].text_content().split()),
                dates[0][:10] if dates else None,
                now,
                payload={"fcc_system": "EDOCS", "attachment_urls": list(attachments.values())},
            )
            if m:
                rows.append(m)
        if not rows and "no results" not in d.text_content().lower():
            raise ValueError("fcc_edocs_blocked_or_contract_unverified")
    for m in rows:
        m.metadata.update(
            provider="fcc_public", fcc_query=query_value(recipe), listing_url=recipe.url
        )
    return rows
