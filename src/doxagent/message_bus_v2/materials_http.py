"""Official public frontend search authentication; never caches news lists."""

import json
from datetime import timedelta
from .materials_sources import SP_TOKEN


async def fetch_listing(adapter, recipe, spec, headers, context):
    if recipe.parser != "materials_spglobal":
        return await adapter._fetch(recipe.url, spec, headers=headers, method=recipe.method)
    cached = getattr(adapter, "_sp_public_search_token", None)
    if not cached or context.requested_at >= cached[0]:
        c = await adapter._fetch(
            SP_TOKEN, spec, headers={"Accept": "application/json", "Referer": recipe.feed}
        )
        if c.status != 200:
            # Production Chrome received the same refusal. Keep this an explicit
            # failed HTTP lane until an authorized browser path is validated.
            return c
        data = json.loads(c.text)
        token = data["token"]
        cached = (
            context.requested_at + timedelta(seconds=min(1800, int(data.get("expiryTime", 900)))),
            token,
        )
        adapter._sp_public_search_token = cached
    c = await adapter._fetch(
        recipe.url, spec, headers={**headers, "Authorization": "Bearer " + cached[1]}
    )
    if c.status == 401:
        adapter._sp_public_search_token = None
    return c
