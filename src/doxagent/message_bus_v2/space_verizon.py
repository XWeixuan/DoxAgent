"""Verizon's public frontend article API and its published browser configuration."""

import re
import time
from urllib.parse import urljoin

from lxml import html


async def capture(adapter, recipe, spec):
    cached = getattr(adapter.http, "_space_verizon_public_config", None)
    if cached is None or cached[0] < time.monotonic():
        page = await adapter._fetch(recipe.feed, spec)
        if page.status != 200:
            raise ValueError("verizon_public_bootstrap_http_" + str(page.status))
        scripts = html.fromstring(page.text).xpath("//script[@src]/@src")
        # Next.js changes chunk IDs on deploy. Search the page's own bounded
        # client chunks, newest page dependencies first, then keep the 1h cache.
        bundles = [u for u in scripts if re.search(r"/\d+-[a-f0-9]+\.js$", u)][-8:]
        match = None
        for bundle in reversed(bundles):
            js = await adapter._fetch(urljoin(recipe.feed, bundle), spec)
            if js.status == 200:
                match = re.search(
                    r'\["(https://www\.verizon\.com/about/nextgen/api)","([^"\s]+)"\]', js.text
                )
            if match:
                break
        if not match:
            raise ValueError("verizon_public_api_config_missing")
        cached = (time.monotonic() + 3600, match[1], match[2])
        adapter.http._space_verizon_public_config = cached
    return await adapter._fetch(
        cached[1] + "/articles?limit=30&type=press_release", spec, headers={"apikey": cached[2]}
    )
