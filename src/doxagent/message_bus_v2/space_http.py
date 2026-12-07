"""Only the public requests used by publisher pages; no challenge solving."""

import re
import time


async def fierce_headers(http, spec):
    cached = getattr(http, "_space_fierce_header", None)
    if cached is None or cached[0] < time.monotonic():
        c = await http.fetch(
            "https://www.fierce-network.com/modules/custom/quartz_apifirst/compiled/quartz-app.js",
            spec,
        )
        match = re.search(r'headers\["Quartz-Request-Key"\]="([^"]+)"', c.text)
        if c.status != 200 or not match:
            raise ValueError("fierce_network_public_client_unavailable")
        cached = (time.monotonic() + 3600, match[1])
        http._space_fierce_header = cached
    return {"Quartz-Request-Key": cached[1]}


async def fetch_listing(adapter, recipe, spec, headers, context):
    if recipe.parser == "space_fcc_edocs":
        # Native full-text search has measured >12s first-byte latency. Give
        # one request its 20s budget instead of starting a duplicate search.
        return await adapter.http.fetch(recipe.url, spec, headers=headers,
                                        method=recipe.method, timeout_seconds=20)
    if recipe.parser == "space_fierce":
        headers = {**headers, **await fierce_headers(adapter.http, spec)}
    if recipe.parser.startswith("space_fcc_") and recipe.parser != "space_fcc_edocs":
        headers = {**headers, "Accept": "application/json"}
        if recipe.parser == "space_fcc_icfs":
            from .space_icfs import capture

            return await capture(adapter, recipe, spec)
    if recipe.parser == "space_verizon":
        from .space_verizon import capture

        return await capture(adapter, recipe, spec)
    return await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)
