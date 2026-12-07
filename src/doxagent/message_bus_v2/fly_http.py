"""Use Northrop's actual public Sitecore browser search request, not its SSG hero."""

import re
import time
from dataclasses import replace
from urllib.parse import urljoin

from lxml import html


async def fetch_listing(adapter, recipe, spec, headers, context):
    if recipe.parser != "fly_northrop":
        return await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)
    config = getattr(adapter.http, "_northrop_public_search", None)
    captures = []
    if config is None or config[2] <= time.monotonic():
        page = await adapter._fetch(recipe.feed, spec)
        captures.append(page)
        if page.status != 200:
            raise ValueError("northrop_bootstrap_http_" + str(page.status))
        scripts = html.fromstring(page.text).xpath("//script[@src]/@src")
        client = next((u for u in scripts if re.search(r"/chunks/9-[\w-]+\.js", u)), None)
        if not client:
            raise ValueError("northrop_news_client_missing")
        script = await adapter._fetch(urljoin(recipe.feed, client), spec)
        captures.append(script)
        # Public search-only configuration embedded in the official carousel client.
        match = re.search(r'\b\w+="(\d+)",\w+="([a-z0-9-]{20,})"', script.text)
        if script.status != 200 or not match:
            raise ValueError("northrop_public_search_configuration_changed")
        config = (*match.groups(), time.monotonic() + 3600)
        adapter.http._northrop_public_search = config
    domain, public_key, _ = config
    host = "discover.sitecorecloud.io"
    capture = await adapter._fetch(
        "https://" + host + "/discover/v2/" + domain,
        replace(spec, domain=host),
        method="POST",
        headers={"Content-Type": "text/plain", "Authorization": public_key},
        json_body={
            "context": {
                "user": {"UUID": "banner-carousel-default-feed"},
                "locale": {"country": "us", "language": "en"},
            },
            "widget": {
                "items": [
                    {
                        "entity": "content",
                        "rfk_id": "global_search_10_4",
                        "search": {
                            "limit": 50,
                            "offset": 0,
                            "content": {},
                            "filter": {
                                "type": "and",
                                "filters": [
                                    {"name": "section", "type": "eq", "value": "news"},
                                    {"name": "is_english", "type": "eq", "value": "true"},
                                ],
                            },
                            "sort": {"value": [{"name": "sort_by_modified_date"}]},
                        },
                    }
                ]
            },
        },
    )
    capture.listing_captures = captures
    return capture
