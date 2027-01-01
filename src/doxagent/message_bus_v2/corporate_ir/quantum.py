"""Official SEALSQ and QCI release lists, without deriving publication from updatedAt."""

import re
from datetime import UTC, datetime

from lxml import html

from ..fintech_extract import rsc_data, walk


def rows(spec, raw):
    doc = html.fromstring(raw)
    out = {}
    if spec.owner_ticker == "LAES":
        for card in doc.xpath('//*[contains(@class,"hs-blog-post-listing__post-content")]'):
            links, dates = card.xpath(".//h2/a"), card.xpath(".//time/@datetime")
            if links and dates:
                a = links[0]
                # HubSpot's attribute has no timezone; the display is in CET.
                # Retain civil-day precision until the article proves a clock.
                out[a.get("href")] = (
                    " ".join(a.text_content().split()),
                    a.get("href"),
                    dates[0][:10],
                    False,
                    "",
                    "",
                    None,
                )
    else:
        for row in walk(rsc_data(doc)):
            if (
                isinstance(row, dict)
                and isinstance(row.get("url"), str)
                and re.fullmatch(r"/news/press-releases/\d{4}/[^/]+/?", row["url"])
                and row.get("title")
            ):
                # Native updatedAt is a modification, not an authoritative
                # publication clock. Article JSON-LD/body can refine it later.
                published = row.get("publishedAt")
                if not isinstance(published, str) or published.startswith("$"):
                    published = None
                out[row["url"]] = (
                    row["title"],
                    row["url"],
                    published,
                    bool(published),
                    "",
                    "",
                    {
                        "guid": row["url"],
                        **(
                            {
                                "updated_at": datetime.fromtimestamp(
                                    row["updatedAt"] / 1000, UTC
                                ).isoformat()
                            }
                            if isinstance(row.get("updatedAt"), (int, float))
                            else {}
                        ),
                    },
                )
    if not out:
        raise ValueError("quantum_ir_listing_empty_or_changed")
    if spec.endpoint_id == "qubt.press":
        # The landing page also lists years before the monitored baseline.
        # They have no reliable publish times and must not become fresh alerts.
        year = max(path.split("/")[3] for path in out)
        return [value for path, value in out.items() if path.split("/")[3] == year]
    return list(out.values())
