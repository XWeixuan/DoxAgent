"""Only the site's actual read-only APIs and publisher HTTP transports."""

from dataclasses import replace


async def fetch_listing(adapter, recipe, spec, headers, context):
    if recipe.parser == "nh_fierce":
        from .biopharma_http import fetch_listing as fierce_fetch

        return await fierce_fetch(
            adapter, replace(recipe, parser="bio_fierce"), spec, headers, context
        )
    if recipe.parser == "nh_mrna":
        headers = {
            **headers,
            "Origin": "https://feeds.issuerdirect.com",
            "Referer": "https://feeds.issuerdirect.com/",
        }
    url = recipe.url
    if recipe.parser == "nh_roche":
        url += "&year=" + str(context.requested_at.year)
    return await adapter._fetch(url, spec, headers=headers, method=recipe.method)
