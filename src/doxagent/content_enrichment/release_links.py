"""Small publisher-declared language aliases from the already fetched document."""

import re
from urllib.parse import urljoin, urlsplit


def release_key(url):
    if not isinstance(url, str) or len(url) > 2048:
        return "", ""
    try:
        p = urlsplit(url)
        host = (p.hostname or "").lower().removeprefix("www.")
        if p.scheme not in {"http", "https"}:
            return "", ""
        if host == "businesswire.com":
            m = re.fullmatch(r"/news/home/(\d+)/[\w-]+(?:/[^?]*)?", p.path)
            return (host + ":" + m[1], "") if m else ("", "")
        if host == "prnewswire.com":
            m = re.fullmatch(r"/news-releases/([^/]+)-(\d{6,})\.html", p.path)
            if m:
                # Same long release slug is also used by regional editions with
                # different IDs. No fuzzy titles or related-story links.
                slug = m[1].casefold()
                alias = host + ":slug:" + slug if len(slug) >= 40 and slug.count("-") >= 5 else ""
                return host + ":" + m[2], alias
    except (TypeError, ValueError):
        pass
    return "", ""


def release_links(root, url):
    own, _ = release_key(url)
    if not own:
        return []
    publisher = own.split(":", 1)[0]
    links = [url]
    # Only head alternate language links, never recommendation/footer anchors.
    for node in root.xpath('//head/link[@rel="alternate"][@hreflang][@href]')[:32]:
        target = urljoin(url, node.get("href"))
        key, _ = release_key(target)
        if key.startswith(publisher + ":") and len(target) <= 2048:
            links.append(target)
    links = list(dict.fromkeys(links))[:32]
    return links if len(links) > 1 else []
