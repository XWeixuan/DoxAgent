"""The Healthcare section uses the same verified Quartz protocol, scoped to its host."""

from dataclasses import replace

from .biopharma_http import fetch_listing


async def fetch_fierce(adapter, recipe, spec, headers, context):
    return await fetch_listing(
        adapter, replace(recipe, parser="bio_fierce"), spec, headers, context
    )
