"""Read only a publisher-owned release scope, in document order."""
from __future__ import annotations

import re

_BLOCKS = frozenset("p h1 h2 h3 h4 h5 h6 div section aside footer blockquote li ol ul dl dt dd pre br hr table tr caption figure figcaption".split())
_SKIP = frozenset("script style nav form button noscript svg template".split())
_MORE = re.compile(r"(?:\b(?:read more|continue reading|read full (?:article|release)|more to follow)|\(\s*more\s*\)|…|\.{3})\s*$", re.I)


# Match tokens in source order. The DOM alone cannot distinguish an explicit
# closing tag from one fabricated by libxml at EOF. Attribute values may contain '>'.
_TAG = re.compile(r"""<(/?)([a-zA-Z][\w:.-]*)(?=[\s/>])(?:[^<>"']++|"[^"]*"|'[^']*')*>""")
_RAW = frozenset({"script", "style", "textarea", "title"})


def _tags(raw):
    pos = 0
    while (start := raw.find("<", pos)) >= 0:
        if raw.startswith("<!--", start):
            end = raw.find("-->", start + 4)
            if end < 0:
                return
            pos = end + 3
            continue
        match = _TAG.match(raw, start)
        if not match:
            pos = start + 1
            continue
        pos = match.end()
        name = match[2].lower()
        if name in _RAW and not match[1]:
            end = re.compile("</" + name + r"\s*>", re.I).search(raw, pos)
            if not end:
                return
            pos = end.end()
            continue
        yield name, bool(match[1])


def cut_document(raw, scope):
    # Count the *selected DOM node* among elements of its type. The same
    # class may be used for an empty intro, the story, and a related card.
    tag = scope.tag
    before = int(scope.xpath(f"count(preceding::{tag}) + count(ancestor::{tag})"))
    depth = tables = 0
    closed = shell = ended = False
    for name, closing in _tags(raw):
        if name in ("body", "html"):
            if closing:
                ended = True
                break
            shell = True
        if closed:
            continue
        if name == tag:
            if not closing and before:
                before -= 1
            elif not closing:
                depth += 1
            elif depth:
                depth -= 1
                if not depth:
                    closed = True
        elif depth and name == "table":
            tables += -1 if closing else 1
    if not closed or tables or (shell and not ended):
        return True
    # A release cannot contain the separate contacts section. This happens
    # when a broken story wrapper is implicitly closed only at the page footer.
    return scope.get("id") == "bw-release-story" and bool(
        scope.xpath('.//*[starts-with(@id, "bw-release-contact-")]'))


def release_text(node):
    """Keep direct text, inline tails, repeats and empty cells. Never stop at a promo-like sentence."""
    fragments = []

    def visit(el):
        tag = el.tag
        if not isinstance(tag, str) or tag in _SKIP or el.get("id") == "tweet-pull-quote":
            return
        if el.get("class") and set(el.get("class").split()) & {
            "et_social_inline", "related-documents-line", "share-button", "recommended-articles",
            "field--name-field-nir-news-teaser", "field--name-field-nir-news-related-photos",
        }:
            return
        # Ondas puts site chrome inside full-news-article. Suppress only
        # identified navigation/copyright blocks, not release footnotes.
        if tag in {"aside", "footer"} and (
            el.get("role") == "navigation"
            or set(el.get("class", "").split()) & {"site-footer", "related-articles", "social-share"}
        ):
            return
        if tag == "footer" and el.xpath('./div[@class="footer-main"]//div[@class="copyright"]'):
            if re.fullmatch(r"© \d{4} Ondas Inc\. All Rights Reserved\.", " ".join(el.text_content().split())):
                return
        if tag in _BLOCKS:
            fragments.append("\n")
        if el.text:
            fragments.append(el.text.replace("\n", " "))
        start = len(fragments)
        for child in el:
            visit(child)
            if child.tail:
                fragments.append(child.tail.replace("\n", " "))
        if tag in {"td", "th"}:
            # Paragraphs inside a cell must not become additional rows.
            fragments[start:] = [" ".join("".join(fragments[start:]).split())]
            fragments.append("\t")
        elif tag in _BLOCKS:
            fragments.append("\n")

    visit(node)
    lines = []
    for line in "".join(fragments).split("\n"):
        if not line.strip():
            continue
        cells = line.split("\t")
        if len(cells) > 1 and not cells[-1].strip():
            cells.pop()
        lines.append("\t".join(" ".join(cell.split()) for cell in cells))
    return "\n\n".join(lines)


def interrupted(text):
    # A state abbreviation, ticker, or table header can itself be "IN"/"FOR".
    last = text.rsplit("\n", 1)[-1]
    return bool(_MORE.search(text) or ("\t" not in last and re.search(
        r"\s(?:subject to|up to|including|approximately|and|with|the|of|to|will|that|for|by|from|at|in|[$€£])$",
        last) and not re.search(r"(?:https?://|www\.)\S+$", last)))


def bounded_short(node, title, text):
    """A matched publisher container and independent content, including tabular announcements."""
    if not title or " ".join(text.split()).casefold() == " ".join(title.split()).casefold():
        return False
    # Require substance beyond the title/CTA. A short table may have no sentences.
    return bool(node.xpath(".//tr[td][preceding-sibling::tr]") or
                (node.xpath(".//p|.//li|.//br") and len(re.findall(r"\w+", text)) >= 5))


def ir_scopes(root, host, generic):
    """Explicit release regions outrank JSON snippets and neighbouring article cards."""
    def css(name):
        return 'contains(concat(" ",normalize-space(@class)," ")," ' + name + ' ")'

    if host == "almonty.com":
        return root.xpath('//*[@id="ewd_blog_body" or @id="ewd_insights_block"]')
    if host == "nebius.com":
        return root.xpath('//*[' + css('yfm_blog') + ']')
    if host == "micron.com":
        return root.xpath('//main//h1/ancestor::div[' + css('cmp-container') + '][1]')
    if host == "news.hims.com":
        main = root.xpath('//*[' + css("post-rich-text") + ' and normalize-space(.)]')
        if not any("post-intro" not in n.get("class", "").split() for n in main):
            return []
        return main + root.xpath('//*[' + css("legal-copy") + ']//*[' + css("disclaimer") + ']')
    if host == "qci-us.com":
        return root.xpath("//main[.//h1 and .//p]")
    # Q4, Nasdaq IR, EQS, HubSpot, Rocket Lab and article-specific templates.
    nodes = root.xpath('//*[@id="hs_cos_wrapper_post_body" or ' +
                       ' or '.join(css(name) for name in (
                           'evergreen-news-body', 'full-release-body', 'full-news-article',
                           'blog__info-description', 'sidebar-layout__main', 'body-rich-text',
                       )) + ']')
    if not nodes:
        nodes = root.xpath('//*[' + css('module-news-details') + ']//*[' + css('module_body') + ']')
    if not nodes and host == "constellationenergy.com":
        nodes = root.xpath('//div[' + css('ce-container') + ' and ' + css('aem-GridColumn--default--10') + ']')
    if not nodes:
        nodes = [n for n in generic if not n.xpath("ancestor::aside|ancestor::nav|ancestor::footer")
                 and not re.search(r"(?:^|[\s_-])(?:card|teaser|related|preview|blog_item)(?:[\s_-]|$)",
                                   n.get("class", ""), re.I)]
    # Keep the outermost container, never just the longest sub-section.
    candidates = set(nodes)
    return [n for n in nodes if not any(p in candidates for p in n.iterancestors())]
