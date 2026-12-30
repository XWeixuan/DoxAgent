"""Only the public requests used by publisher pages; no challenge solving."""

import re
import time
import logging

log = logging.getLogger(__name__)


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
        if recipe.parser == "space_fcc_ecfs":
            capture = await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)
            # Production's continuously used client can stay denied while a
            # fresh client on the exact same exit/query succeeds. Retire only
            # this idle HTTP generation; the next normal poll opens a new one.
            # Keep this 403 visible, with no immediate retry or extra traffic.
            clients = getattr(adapter.http, "clients", None)
            now = time.monotonic()
            if (capture.status == 403 and clients is not None
                    and now - getattr(adapter.http, "_fcc_ecfs_reset_at", float("-inf")) >= 60):
                key = (spec.domain, spec.route)
                current = clients.clients.get(key)
                if clients.retire(key, current):
                    adapter.http._fcc_ecfs_reset_at = now
                    log.warning("fcc_ecfs_http_generation_retired status=403 route=%s", spec.route)
            return capture
    if recipe.parser == "space_verizon":
        from .space_verizon import capture

        return await capture(adapter, recipe, spec)
    return await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)
