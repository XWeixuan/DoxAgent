"""Use Anduril's actual public browser search client; never treat its SSG hero as the news list."""

import re
import time
from dataclasses import replace
from urllib.parse import urljoin

from lxml import html


async def fetch_listing(adapter, recipe, spec, headers, context):
    if recipe.parser == "aviation_ain":
        return await adapter._fetch(
            recipe.url,
            spec,
            method="POST",
            json_body={
                "limit": 20,
                "field_name": "field_ain_subject_area",
                "field_value": "84",
                "offset": 0,
            },
        )
    if recipe.parser != "aviation_anduril":
        return await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)
    # Public frontend search-only configuration, discovered once per HTTP client.
    # No user credentials, private CMS token, localStorage, or browser is needed.
    config = getattr(adapter.http, "_anduril_public_search", None)
    if config is None or config[2] < time.monotonic():
        page = await adapter._fetch(recipe.url, spec)
        if page.status != 200:
            raise ValueError("anduril_public_bootstrap_http_" + str(page.status))
        scripts = html.fromstring(page.text).xpath("//script[@src]/@src")
        app = next(
            (u for u in scripts if re.fullmatch(r"(?:/)?assets/js/app\.[\w-]+\.js", u)), None
        )
        if not app:
            raise ValueError("anduril_browser_client_not_found")
        script = await adapter._fetch(urljoin(recipe.url, app), spec)
        if script.status != 200:
            raise ValueError("anduril_browser_client_unavailable")
        match = re.search(r'searchClient\("([A-Z0-9]+)","([a-z0-9]+)"\)', script.text)
        if not match:
            raise ValueError("anduril_public_search_configuration_changed")
        config = (match[1], match[2], time.monotonic() + 3600)
        adapter.http._anduril_public_search = config
    app_id, search_key, _ = config
    host = app_id.lower() + "-dsn.algolia.net"
    # Same news filter as the site's NewsListSlice, including its Voyager exclusion.
    return await adapter._fetch(
        "https://" + host + "/1/indexes/content/query",
        replace(spec, domain=host),
        method="POST",
        headers={"X-Algolia-Application-Id": app_id, "X-Algolia-API-Key": search_key},
        json_body={
            "query": "",
            "filters": '_type:article AND NOT categories:"voyager"',
            "page": 0,
            "hitsPerPage": 30,
        },
    )
