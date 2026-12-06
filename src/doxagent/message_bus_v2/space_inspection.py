"""Publisher-specific completeness boundaries, without weakening shared quality gates."""

from lxml import html

from doxagent.content_enrichment.quality import inspect_html


def inspect_lightreading(raw, url, title, **kwargs):
    d = html.fromstring(raw)
    bodies = d.xpath('//div[contains(concat(" ",@class," ")," ArticleBase-BodyContent_Article ")]')
    heads = d.xpath("//h1")
    if len(bodies) != 1 or len(heads) != 1:
        return inspect_html(raw, url, title, **kwargs)
    # The HTML <article> tag on this site only wraps its teaser. The actual body
    # follows in a separate div; accepting that teaser as SHORT_FULL loses facts.
    metadata = "".join(
        html.tostring(n, encoding="unicode")
        for n in d.xpath(
            '//link[@rel="canonical"]|//script[@type="application/ld+json"]|//meta[@property="article:published_time"]'
        )
    )
    page = (
        "<html><head>"
        + metadata
        + "</head><body><article>"
        + html.tostring(heads[0], encoding="unicode")
        + html.tostring(bodies[0], encoding="unicode")
        + "</article></body></html>"
    )
    return inspect_html(page, url, title, **kwargs)
