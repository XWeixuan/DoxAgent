"""Public IR contracts: UAMY's complete PDF announcements and Almonty's native posts."""

import json
import re
from html import unescape
from lxml import html
from dateutil.parser import parse as parse_date


def listing_rows(spec, raw):
    rows = []
    if spec.owner_ticker == "UAMY":
        d = html.fromstring(raw)
        for card in d.xpath(
            '//*[contains(concat(" ",normalize-space(@class)," ")," type-press-release ")]'
        ):
            links = card.xpath('.//a[contains(@href,".pdf")]')
            dates = [
                s.strip()
                for s in card.itertext()
                if re.fullmatch(r"\s*[A-Za-z]+ \d{1,2}, \d{4}\s*", s)
            ]
            if links and dates:
                rows.append(
                    (
                        " ".join(links[0].text_content().split()),
                        links[0].get("href"),
                        parse_date(dates[0]).date().isoformat(),
                        False,
                        "",
                        "",
                        None,
                    )
                )
    elif spec.owner_ticker == "ALM":
        for r in json.loads(raw):
            # The requested page's "All" filter includes these official categories,
            # including CEO Newsletter and Insights; do not silently lose them.
            if not set(r["categories"]).intersection({5, 7, 8, 13, 14, 21, 25, 63, 65, 73}):
                continue
            rows.append(
                (
                    unescape(r["title"]["rendered"]),
                    r["link"],
                    r["date_gmt"] + "Z",
                    True,
                    "",
                    "",
                    str(r["id"]),
                )
            )
    else:
        raise ValueError("unknown_materials_ir_owner")
    if not rows:
        raise ValueError("materials_ir_listing_changed")
    return rows


async def pdf_body(http, spec, record):
    from ..technology_sources import TechnologyHttp, TechnologySource
    from ..fintech_body import document_body

    if http.routed_http is None:
        http.routed_http = TechnologyHttp(purpose="BODY")
    return await document_body(
        http.routed_http,
        TechnologySource(
            spec.endpoint_id,
            spec.display_name,
            "usantimony.com",
            (),
            (),
            route=spec.parser_parameters.get("http_route", "direct"),
        ),
        record,
    )
