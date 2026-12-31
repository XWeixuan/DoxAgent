"""Read only a publisher-owned release scope, in document order."""
from __future__ import annotations

import re

_BLOCKS = frozenset("p h1 h2 h3 h4 h5 h6 div section blockquote li ol ul dl dt dd pre br hr table tr caption figure figcaption".split())
_SKIP = frozenset("script style nav footer aside form button noscript svg template".split())
_MORE = re.compile(r"(?:\b(?:read more|continue reading|read full (?:article|release)|more to follow)|\(\s*more\s*\)|…|\.{3})\s*$", re.I)


def cut_document(raw, scope):
    # lxml silently invents missing end tags at EOF. Check the original bytes'
    # decoded markup before trusting a long, apparently grammatical paragraph.
    lower = raw.lower()
    if ("<html" in lower or "<body" in lower) and not ("</html>" in lower or "</body>" in lower):
        return True
    # A closed HTML shell can still contain a cut article. Locate this
    # element, not a same-tag wrapper in the navigation or an earlier card.
    tag = scope.tag
    key = "id" if scope.get("id") else "class" if scope.get("class") else None
    start = 0
    if not key and tag == "article" and lower.rfind("<article") > lower.rfind("</article>"):
        return True
    if key:
        name = re.escape(scope.get(key).lower())
        opening = re.search(r"<" + tag + r"\b[^>]*?\s" + key + r"""\s*=\s*["']""" + name + r"""["']""", lower)
        if opening:
            start = opening.start()
    depth = 0
    for match in re.compile(r"</?" + tag + r"(?=[>\s])").finditer(lower, start):
        if match[0][1] != "/":
            depth += 1
        elif depth:
            depth -= 1
            if not depth:
                break
    else:
        return True
    if scope.xpath(".//table") and lower.count("<table") > lower.count("</table>"):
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
    return bool(_MORE.search(text) or re.search(
        r"\s(?:and|or|with|the|of|to|including|subject to|approximately|up to|will|that|for|by|from|at|in)$"
        r"|\s[$€£]$", text, re.I))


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
        if not main:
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
