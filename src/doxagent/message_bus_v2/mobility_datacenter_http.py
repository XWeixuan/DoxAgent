"""Aurora's published newsroom uses the same public search API as its front end."""

import re
import time

from .technology_sources import TechnologySource


async def aurora_newsroom(http):
    cached = getattr(http, "_aurora_public_search", None)
    if not cached or cached[0] < time.monotonic():
        spec = TechnologySource("aur.newsroom", "Aurora Newsroom", "aurora.tech", (), ())
        bootstrap = await http.fetch("https://aurora.tech/newsroom/", spec)
        if bootstrap.status != 200:
            return bootstrap
        app = re.search(r'algoliaAppId:"([A-Z0-9]+)"', bootstrap.text)
        key = re.search(r'algoliaSearchApiKey:"([a-f0-9]+)"', bootstrap.text)
        if not app or not key:
            raise ValueError("aurora_public_search_config_missing")
        # Only the browser's public search key; never use CMS preview credentials.
        cached = (time.monotonic() + 3600, app[1], key[1])
        http._aurora_public_search = cached
    _, app, key = cached
    host = app.lower() + "-dsn.algolia.net"
    spec = TechnologySource("aur.newsroom", "Aurora Newsroom", host, (), ())
    return await http.fetch(
        "https://" + host + "/1/indexes/dev_AURORA_published_desc/query",
        spec,
        method="POST",
        headers={"X-Algolia-Application-Id": app, "X-Algolia-API-Key": key},
        json_body={
            "facetFilters": ["sys.contentType.sys.id:newsPage"],
            "hitsPerPage": 30,
            "distinct": False,
            "attributesToRetrieve": [
                "fields.title",
                "fields.slug",
                "fields.publishedAt",
                "fields.externalUrl",
                "fields.eventDateTime",
                "publishedAt",
                "sys",
            ],
            "attributesToHighlight": [],
            "attributesToSnippet": [],
        },
    )
