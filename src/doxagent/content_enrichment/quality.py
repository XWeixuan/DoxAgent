"""Article-scoped candidates and deterministic completeness evidence for V2 only."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlparse

from lxml import html as html_parser  # type: ignore[import-untyped]

from doxagent.content_enrichment.publisher_documents import (
    READER_HEADER_HOSTS,
    apply_document,
    body_nodes,
    publisher_host,
    same_article,
)
from doxagent.content_enrichment.strategies import legacy_strategy_ref
from doxagent.content_enrichment.strategies.adapters import (
    READER_HEADER_STRATEGIES,
    apply_candidate_overrides,
    article_node_options,
    prepare_document,
    select_article_nodes,
)
from doxagent.monitoring.media_enrichment import _default_extractor


def clean(text: str) -> str:
    return re.sub(r"[ \t]+", " ", text).strip()


def tokens(text: str) -> set[str]:
    latin = set(re.findall(r"[a-z0-9]{3,}", text.lower())) - {
        "the",
        "and",
        "for",
        "with",
        "from",
        "this",
        "that",
        "stock",
        "stocks",
    }
    # Korean and Chinese feed/page headlines often differ by a short editorial
    # prefix. Latin-only tokens make unrelated CJK headlines indistinguishable.
    cjk = {
        run[index : index + 2]
        for run in re.findall(r"[\u3400-\u9fff\uac00-\ud7a3]+", text.casefold())
        for index in range(max(1, len(run) - 1))
    }
    hebrew = set(re.findall(r"[\u05d0-\u05ea]{2,}", text))
    cyrillic = set(re.findall(r"[\u0400-\u04ff]{2,}", text.casefold()))
    return latin | cjk | hebrew | cyrillic


def title_match(left: str, right: str) -> bool:
    a, b = tokens(left), tokens(right)
    return bool(a and b and len(a & b) / min(len(a), len(b)) >= 0.45)


def yahoo_revised_title_verified(
    info: Inspection, url: str, provider_summary: str | None, strategy_ref: str | None
) -> bool:
    """Accept a revised Yahoo headline only with same-article and body evidence."""
    if (
        (strategy_ref or legacy_strategy_ref(url)) != "builtin:yahoo@1"
        or info.page_kind != "article"
        or info.access_reason
        or info.publisher_links
        or info.expansion_required
        or not info.headline
        or not provider_summary
        or len(provider_summary) < 120
    ):
        return False
    requested, canonical = urlparse(url), urlparse(info.canonical)
    if (
        requested.hostname != "finance.yahoo.com"
        or canonical.hostname != requested.hostname
        or canonical.path.rstrip("/") != requested.path.rstrip("/")
        or "/articles/" not in requested.path
    ):
        return False
    summary_tokens = tokens(provider_summary)
    if len(summary_tokens) < 14:
        return False
    return any(
        candidate.structured
        and len(candidate.text) >= 800
        and len(summary_tokens & tokens(candidate.text[:900])) / len(summary_tokens) >= 0.6
        for candidate in info.candidates
    )


@dataclass(frozen=True)
class Candidate:
    text: str
    method: str
    structured: bool = False
    headline: str = ""
    scope_priority: int = 0
    complete: bool = False

    def summary(self) -> dict[str, Any]:
        return {
            "method": self.method,
            "chars": len(self.text),
            "sha256": hashlib.sha256(self.text.encode()).hexdigest(),
            "structured": self.structured,
        }


@dataclass
class Inspection:
    candidates: list[Candidate] = field(default_factory=list)
    headline: str = ""
    canonical: str = ""
    publisher_links: list[str] = field(default_factory=list)
    page_kind: str = "unknown"
    access_reason: str | None = None
    interactive_challenge: bool = False
    expansion_required: bool = False
    subscription_article: bool = False
    canonical_article_match: bool = False
    publisher_published_at: str | None = None
    publisher_release_urls: list[str] = field(default_factory=list)


CHALLENGE = re.compile(
    r"verify (?:that )?you are human|press\s*(?:&|and)\s*hold|checking your browser|"
    r"access to this page has been denied|datadome device check|px-captcha|"
    r"this page maybe requiring captcha|prove you are not a robot|人工验证挑战|"
    r"access is temporarily restricted|unusual activity from your (?:device|network)|"
    r"automated \(bot\) activity|use of developer or inspection tools|"
    r"enable javascript and cookies to continue|performing security verification|"
    r"verifies you are not a bot|automated bot check in progress|drag the handle to the target",
    re.I,
)
WALL = re.compile(
    r"subscribe to (?:continue|read|unlock)|subscription (?:plan is )?required|"
    r"upgrade to read|sign in to (?:continue|read)|log in to (?:continue|read)|"
    r"(?:silver or gold|premium) subscription.{0,50}(?:required|access)|"
    r"unlock (?:this|the full) article|already a subscriber\??\s*(?:sign|log) in|"
    r"the article requires paid subscription|"
    r"create (?:a )?free account to (?:read|continue)|创建免费账号以阅读全文",
    re.I,
)
EXPAND = re.compile(r"^(?:continue reading|read more|show more|read full article)$", re.I)


def short_subscription_preview(text: str) -> bool:
    return bool(len(text)<3000 and re.search(r'already a subscriber',text,re.I)
        and re.search(r'billed annually|one subscription\s*:',text,re.I))


def _json_articles(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [node for item in value for node in _json_articles(item)]
    if not isinstance(value, dict):
        return []
    result = []
    kind = value.get("@type", "")
    if any(k in str(kind).lower() for k in ("article", "blogposting", "reportage")):
        result.append(value)
    for key in ("@graph", "mainEntity", "article"):
        result.extend(_json_articles(value.get(key)))
    return result


def _node_text(node: Any, *, sa_body: bool = False, street_body: bool = False) -> str:
    # Work on a copy: selectors and access evidence need the original document.
    copy = html_parser.fromstring(html_parser.tostring(node))
    for junk in copy.xpath(
        ".//script|.//style|.//nav|.//aside|.//footer|.//header|.//button|.//form|"
        './/*[contains(@class,"related") or contains(@class,"recommend") '
        'or contains(@class,"advert") or contains(@class,"share-button")]'
    ):
        junk.drop_tree()
    paragraphs = copy.xpath(".//p|.//h2|.//h3|.//li|.//table")
    if not paragraphs:
        return clean(copy.text_content())
    lines = []
    for paragraph in paragraphs:
        # Do not duplicate table cells or nested list paragraphs.
        if any(
            parent.tag in {"li", "table"}
            for parent in paragraph.iterancestors()
            if parent is not copy
        ):
            continue
        text = clean(paragraph.text_content())
        if (
            street_body
            and paragraph.tag in {"h2", "h3"}
            and re.fullmatch(r"About the authors?", text, re.I)
        ):
            break
        if (
            sa_body
            and paragraph.tag in {"h2", "h3"}
            and re.fullmatch(r"More on my IG service", text, re.I)
        ):
            break
        if re.match(
            r"^(?:Sign up for our (?:daily|weekly) news|You also may be interested in|"
            r"(?:Where )?Should You Invest \$1,000\b.*?\bRight Now\?|Featured Articles and Offers|"
            r"Click here for the latest technology news|"
            r"Read the latest financial and business news)",
            text,
            re.I,
        ):
            break
        if re.match(
            r"^Warning! GuruFocus has detected|^Is .{1,25} fairly valued\? Test your thesis", text
        ):
            continue
        if text and not EXPAND.fullmatch(text) and text not in lines:
            lines.append(text)
    return "\n\n".join(lines)


def render_bootstrap_document(html, root=None):
    """Shared evidence for an unfinished AWS bootstrap, not an access denial."""
    return ('awsWafCookieDomainList' in html and ('challenge.js' in html or 'gokuProps' in html)
            and (root is None or not root.xpath('//article//p|//*[@itemprop="articleBody"]//p|//*[contains(@class,"article-content") or contains(@class,"article-body")]//p')))


def inspect_html(
    html: str,
    url: str,
    expected_title: str | None,
    *,
    strategy_ref: str | None = None,
    strategy_parameters: dict[str, Any] | None = None,
    generic_extraction: bool = True,
    ir_release: bool = False,
) -> Inspection:
    result = Inspection()
    if not html.strip():
        return result
    try:
        # A fragment parsed with fromstring can gain a synthetic wrapping div.
        release_page = ir_release or publisher_host(url) == "businesswire.com"
        root = html_parser.document_fromstring(html) if release_page else html_parser.fromstring(html)
    except (ValueError, html_parser.etree.ParserError):
        return result
    from .publisher_cleanup import clean_document, clean_candidates
    if clean_document(root, url):
        html = html_parser.tostring(root, encoding="unicode")
    strategy = strategy_ref or legacy_strategy_ref(url)
    parameters = strategy_parameters or {}
    if (urlparse(url).hostname or '').lower() in {'pcguide.com','www.pcguide.com'}:
        # Embedded deal cards expand their own product descriptions. They are
        # neither missing article text nor material for the accepted news body.
        for node in root.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," deal-block ") '
                               'or contains(concat(" ",normalize-space(@class)," ")," deal-blocks ") '
                               'or contains(concat(" ",normalize-space(@class)," ")," author-in-content ") '
                               'or contains(concat(" ",normalize-space(@class)," ")," infin-affiliate-info ")]'):
            if node.getparent() is not None:
                node.drop_tree()
    for selector in parameters.get("remove_xpath", []):
        if isinstance(selector, str):
            for node in root.xpath(selector):
                if hasattr(node, "drop_tree"):
                    node.drop_tree()
    headlines = root.xpath("//h1//text()")
    result.headline = clean(" ".join(headlines))
    if not result.headline:
        result.headline = next(iter(root.xpath('//meta[@property="og:title"]/@content')), "")
    result.canonical = next(iter(root.xpath('//link[@rel="canonical"]/@href')), "")
    if strategy == "builtin:reuters@1" and result.canonical:
        requested, canonical = urlparse(url), urlparse(result.canonical)
        result.canonical_article_match = (
            requested.hostname in {"reuters.com", "www.reuters.com"}
            and canonical.hostname in {"reuters.com", "www.reuters.com"}
            and requested.path.rstrip("/") == canonical.path.rstrip("/")
        )
    visible = clean(" ".join(root.xpath("//text()[not(ancestor::script or ancestor::style)]")))
    title = clean(" ".join(root.xpath("//title/text()")))
    alternatives = [result.headline, *root.xpath('//meta[@property="og:title"]/@content'), title]
    if expected_title:
        result.headline = next(
            (h for h in alternatives if title_match(h, expected_title)), result.headline
        )
    # WAF bootstrap documents are not articles, even when served as HTTP 202.
    # Do this before title matching: otherwise the browser fallback is never reached.
    if root.xpath(
        '//*[@id="px-captcha-wrapper" and '
        'contains(concat(" ",normalize-space(@class)," ")," px-captcha-visible ")]'
    ):
        result.page_kind, result.access_reason = "challenge", "challenge_required"
        result.interactive_challenge = True
        return result
    has_article_body = bool(
        root.xpath(
            '//article//p|//*[@itemprop="articleBody"]//p|'
            '//*[contains(@class,"article-content") or contains(@class,"article-body")]//p'
        )
    )
    if not has_article_body:
        if root.xpath('//*[@id="drag-captcha"]'):
            result.page_kind, result.access_reason = "challenge", "challenge_required"
            result.interactive_challenge = True
            return result
        if publisher_host(url) in {"moomoo.com", "futunn.com"} and title == "Document" and not root.xpath("//h1|//p"):
            result.page_kind, result.access_reason = "app_shell", "render_required"
            return result
        captcha_frame = any(
            (urlparse(src).hostname or "").endswith(".captcha-delivery.com")
            for src in root.xpath("//iframe/@src")
        )
        if render_bootstrap_document(html,root):
            result.page_kind, result.access_reason = "app_shell", "render_required"
            return result
        if (
            ("captcha-delivery.com" in html and "Please enable JS" in visible)
            or captcha_frame
            or ("/cdn-cgi/challenge-platform/" in html and "_cf_chl_opt" in html)
            or re.search(r"access denied.*cloudflare|cloudflare to restrict access", title, re.I)
        ):
            result.page_kind, result.access_reason = "challenge", "challenge_required"
            result.interactive_challenge = captcha_frame
            return result
    if CHALLENGE.search(title) or (CHALLENGE.search(visible) and not root.xpath("//article//p")):
        result.page_kind, result.access_reason = "challenge", "challenge_required"
        return result
    path = urlparse(url).path.lower()
    if publisher_host(url) == "bloomberg.com":
        if (not has_article_body and re.search(r"are you a robot", title, re.I)
                and root.xpath('//*[@id="px-captcha" or @id="px-captcha-wrapper"]')):
            result.page_kind, result.access_reason = "challenge", "challenge_required"
            result.interactive_challenge = True
            return result
        from .bloomberg import inspect_document
        return inspect_document(root, url, result, candidate_type=Candidate, node_text=_node_text)
    if (
        (urlparse(url).hostname or '').lower() == 'investorshub.advfn.com'
        and path.rstrip('/').endswith('/news')
        and root.xpath('//div[contains(concat(" ",normalize-space(@class)," ")," quote-news-item ")]'
                       '//a[contains(@href,"/stock-news/") or contains(@href,"/market-news/article/")]')
    ):
        # This is a verified news-list document. Running article extraction over
        # all cards on every access only consumes browser/CPU time; the adapter
        # still validates the requested ticker, links and publication dates.
        result.page_kind = 'listing'
        return result
    if (
        (urlparse(url).hostname or "").lower() in {"www.investing.com", "investing.com"}
        and path.startswith("/equities/")
        and path.rstrip("/").endswith("-news")
        and root.xpath('//*[@data-test="article-item"]//*[@data-test="article-title-link"]')
    ):
        # News cards are <article> too, but are not the article being verified.
        # In particular, do not cold-run a body extractor over this ad-heavy list.
        result.page_kind = "listing"
        return result
    if (
        (urlparse(url).hostname or "").lower() in {"www.reuters.com", "reuters.com"}
        and path.rstrip("/") == "/site-search"
        and root.xpath("//main")
        and re.search(r"Search results for", visible, re.I)
    ):
        # A rendered Reuters search document is a normal listing, not an article
        # or an unresolved WAF. A matching URL/empty shell alone is not proof.
        result.page_kind = "listing"
        return result
    if prepare_document(
        strategy,
        root,
        url,
        expected_title,
        result,
        title_match=title_match,
    ):
        return result
    if re.search(r"/(?:quote|quotes|search)(?:/|$)", path) or path.rstrip("/") == "/market-news":
        result.page_kind = "quote" if "/quote" in path else "listing"
        return result
    generic_nodes = root.xpath(
        '//*[@data-testid="article-body"]|//*[@itemprop="articleBody"]|'
        '//*[contains(concat(" ",normalize-space(@class)," ")," caas-body ")]|'
        '//*[contains(@class,"article-body") or contains(@class,"articleBody") '
        'or contains(@class,"body-content") or contains(@class,"article-content")]|//article'
    )
    configured_nodes = []
    for selector in parameters.get("body_xpath", []):
        if isinstance(selector, str):
            configured_nodes.extend(root.xpath(selector))
    configured_nodes = configured_nodes or body_nodes(root, url)
    strategy_document = select_article_nodes(strategy, root, path, generic_nodes, configured_nodes)
    article_nodes = strategy_document.article_nodes
    if publisher_host(url) in {"prnewswire.com", "newsfilecorp.com"}:
        article_nodes = body_nodes(root, url)
    if publisher_host(url) == "investing.com":
        # Title wrappers and page-wide extraction include promotions and the
        # footer disclosure. Only publisher article scopes can certify a body.
        article_nodes = root.xpath(
            '//*[@id="article"]|//*[@data-test="article-content"]|//*[@itemprop="articleBody"]'
        )
        if not article_nodes and result.headline:
            article_nodes = [node for node in root.xpath("//article[.//h1][.//p]")
                             if title_match(clean(node.xpath(".//h1")[0].text_content()), result.headline)]
    bw_release = publisher_host(url) == "businesswire.com"
    scoped_text = None
    if ir_release or bw_release:
        from .release_text import bounded_short, cut_document, interrupted, ir_scopes, release_text

        if bw_release:
            article_nodes = body_nodes(root, url)
        else:
            article_nodes = ir_scopes(root, publisher_host(url), article_nodes)
        multipart = ir_release and publisher_host(url) == "news.hims.com"
        if not article_nodes or (len(article_nodes) != 1 and not multipart):
            result.access_reason = "publisher_article_body_missing"
            return result
        if any(cut_document(html, node) for node in article_nodes):
            result.access_reason = "incomplete_extract"
            return result
        for scope in article_nodes:
            headings = scope.xpath(".//h1")
            if headings and expected_title and not any(
                title_match(clean(n.text_content()), expected_title) for n in headings
            ):
                result.access_reason = "publisher_identity_mismatch"
                return result
        # Check the article itself before appending any separately published notes.
        parts = [release_text(node) for node in article_nodes]
        if not parts[0] or any(interrupted(part) for part in parts if part):
            result.access_reason = "incomplete_extract"
            return result
        scoped_text = "\n\n".join(part for part in parts if part)
        generic_extraction = False
    gate_text = scoped_text or " ".join(_node_text(n) for n in article_nodes) or visible
    if re.search(
        r"This headline only article is a sample of real.time intelligence", gate_text, re.I
    ):
        result.access_reason = "headline_only_source"
    wall = WALL.search(gate_text)
    if wall:
        result.access_reason = (
            "login_required"
            if re.search(r"sign in|log in|free account|免费账号", wall[0], re.I)
            else "subscription_required"
        )
    for script in root.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            articles = _json_articles(json.loads(script))
        except (ValueError, TypeError):
            continue
        for article in articles:
            headline = str(article.get("headline") or article.get("name") or "")
            if publisher_host(url) == "investing.com" and (
                not headline or not result.headline or not title_match(headline, result.headline)
            ):
                continue
            if headline and expected_title and not title_match(headline, expected_title):
                continue
            published = article.get("datePublished")
            if (
                isinstance(published, str)
                and headline
                and expected_title
                and title_match(headline, expected_title)
            ):
                try:
                    stamp = datetime.fromisoformat(published.replace("Z", "+00:00"))
                    if stamp.tzinfo is not None:
                        result.publisher_published_at = stamp.isoformat()
                except ValueError:
                    pass
            body = article.get("articleBody")
            result.subscription_article |= article.get("isAccessibleForFree") in (
                False,
                "False",
                "false",
            )
            if isinstance(body, str) and body.strip():
                body = html_parser.fromstring("<div>" + body + "</div>").text_content()
                result.candidates.append(
                    Candidate(clean(body), "json_ld_article_body", True, headline)
                )
    if scoped_text:
        # A JSON lead, unrelated card or whole-page reader cannot fill missing sections.
        for snippet in result.candidates:
            if (snippet.method == "json_ld_article_body" and len(snippet.text) > len(scoped_text)
                    and " ".join(snippet.text.split()).startswith(" ".join(scoped_text.split()) + " ")):
                result.access_reason = "incomplete_extract"
                return result
        scoped = article_nodes[0]
        identified = expected_title and result.headline and title_match(result.headline, expected_title)
        short = (not bw_release and identified and not result.subscription_article
                 and scoped not in generic_nodes and bounded_short(scoped, expected_title, scoped_text))
        result.candidates = [Candidate(scoped_text, "ir_release_body", True, result.headline, 40,
                                       complete=bool(short))]
        result.expansion_required |= any(
            EXPAND.fullmatch(clean(n.text_content()))
            for scope in article_nodes for n in scope.xpath(".//a|.//button")
        )
    for node in ([] if scoped_text else article_nodes):
        text = _node_text(node, **article_node_options(strategy))
        if text:
            result.candidates.append(
                Candidate(
                    text,
                    "article_dom",
                    True,
                    result.headline,
                    (5 + sum(parent.tag == "article" for parent in node.iterancestors()))
                    if node.tag == "article"
                    else 10,
                )
            )
    # Challenge inspection needs document/access evidence, not a cold-loaded
    # generic body extractor. Normal body acceptance keeps the full cascade.
    extracted = (
        _default_extractor()(html)
        if generic_extraction and publisher_host(url) not in {"investing.com", "prnewswire.com", "newsfilecorp.com"}
        else None
    )
    if extracted:
        result.candidates.append(
            Candidate(clean(extracted), "trafilatura", bool(article_nodes), result.headline)
        )
    expansion_root = apply_candidate_overrides(
        strategy,
        root,
        url,
        path,
        html,
        expected_title,
        result,
        strategy_document,
        clean=clean,
        title_match=title_match,
        node_text=_node_text,
        candidate_type=Candidate,
    )
    if scoped_text:
        expansion_root = article_nodes[0]
    publisher_root = None if ir_release and not bw_release else apply_document(
        root, url, expected_title, result, title_match=title_match,
        candidate_type=Candidate, node_text=_node_text, release_body=scoped_text)
    if publisher_root is not None:
        expansion_root = publisher_root
    # Only semantically identified original-article links; never arbitrary external assets.
    for link in expansion_root.xpath(".//a[@href]"):
        label = clean(link.text_content())
        if len(label) > 100:
            continue
        href = urljoin(url, link.get("href"))
        if urlparse(href).scheme not in {"http", "https"} or not urlparse(href).hostname:
            continue
        if re.search(r"\.(?:jpg|jpeg|png|gif|webp|svg|avif)$", urlparse(href).path, re.I):
            continue
        if EXPAND.fullmatch(label) or re.search(
            r"read (?:the )?(?:original|full) article|view original", label, re.I
        ):
            if (publisher_host(url) == publisher_host(href) == "investing.com"
                    and urlparse(href).path.rstrip("/") != urlparse(url).path.rstrip("/")):
                # Country editions link to other stories with "Read more".
                # A brand-local reference is not the original of this article.
                continue
            if urlparse(href).hostname != urlparse(url).hostname:
                result.publisher_links.append(href)
            elif urlparse(href).path == urlparse(url).path:
                result.expansion_required = True
            elif re.search(r"(?:original|full) article|continue reading", label, re.I):
                result.publisher_links.append(href)
    result.expansion_required |= any(
        EXPAND.fullmatch(clean(node.text_content())) is not None
        for node in expansion_root.xpath(".//button")
    )
    if "/video/" in path or "/ibd-videos/" in path or "jwplayer.com" in urlparse(url).netloc or "/previews/" in path:
        result.page_kind = "media"
    elif article_nodes or any(c.method == "json_ld_article_body" for c in result.candidates):
        result.page_kind = "article"
    elif not result.candidates and re.search(r"flutter|__next|id=[\"']root[\"']", html, re.I):
        result.page_kind = "app_shell"
    return clean_candidates(result, url)


def inspect_reader(
    text: str,
    url: str,
    expected_title: str | None,
    *,
    strategy_ref: str | None = None,
) -> Inspection:
    result = Inspection(page_kind="article")
    if publisher_host(url) == 'stocktwits.com' and urlparse(url).path.startswith('/symbol/'):
        result.page_kind, result.access_reason = 'quote', 'non_article_target'
        return result
    source_header = next((line[12:].strip() for line in text.splitlines()
                          if line.startswith("URL Source: ")), "")
    if source_header and not same_article(source_header, url):
        result.access_reason = "publisher_identity_mismatch"
        return result
    if publisher_host(url) == "investors.com" and "/ibd-videos/" in urlparse(url).path:
        result.page_kind, result.access_reason = "media", "unsupported_media"
        return result
    if CHALLENGE.search(text[:2000]):
        result.page_kind, result.access_reason = "challenge", "challenge_required"
        return result
    if short_subscription_preview(text):
        # A short reader preview plus a paid offer is not full article evidence.
        # Keep ordinary subscription footers on long, complete articles usable.
        result.access_reason='subscription_required'
        result.subscription_article=True
        return result
    # Locate article heading; do not fall back to arbitrary navigation text for Yahoo.
    lines = text.splitlines()
    heads = []
    for i, line in enumerate(lines):
        heading = re.match(r"^#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            heads.append((i, heading[1]))
        elif i + 1 < len(lines) and line.strip() and re.fullmatch(r"[=-]{3,}", lines[i+1].strip()):
            heads.append((i+1, line.strip()))
    matching = [(i, h) for i, h in heads if expected_title and title_match(h, expected_title)]
    if publisher_host(url) in {'stocktwits.com', 'streetinsider.com'} and not any(
        line.startswith('# ') and expected_title and title_match(line[2:], expected_title)
        for line in lines
    ):
        matching = []  # Chapter headings are not a substitute for the document title.
    strategy = strategy_ref or legacy_strategy_ref(url)
    if not matching and (strategy in READER_HEADER_STRATEGIES or strategy=='builtin:generic@1'
                         or publisher_host(url) in READER_HEADER_HOSTS):
        # These observed reader templates start directly with the article after their headers.
        title_header = next((line[7:].strip() for line in lines if line.startswith("Title: ")), "")
        marker = next((i for i, line in enumerate(lines) if line == "Markdown Content:"), None)
        source = next((line[12:].strip() for line in lines if line.startswith("URL Source: ")), "")
        trusted_header = strategy not in {'builtin:benzinga@1','builtin:generic@1'} or source == url
        if publisher_host(url) in READER_HEADER_HOSTS:
            trusted_header = same_article(source, url)
        if (
            marker is not None
            and expected_title
            and title_match(title_header, expected_title)
            and trusted_header
        ):
            matching = [(marker, title_header)]
    if not matching:
        if WALL.search(text):
            result.access_reason = "subscription_required"
        return result
    start, result.headline = matching[0]
    selected: list[str] = []
    in_ad = False
    for offset, line in enumerate(lines[start + 1 :], start+1):
        plain = clean(re.sub(r"^[#>*\s]+", "", line))
        if publisher_host(url) == 'stocktwits.com':
            if line.startswith('Read Next[') or plain == 'Advertisement|Remove ads.':
                continue  # An inline recommendation can precede more of the same article.
            if re.fullmatch(r'#{1,6}\s+Latest News\s*', line, re.I):
                break
        if publisher_host(url) == 'streetinsider.com' and re.fullmatch(
            r'You (?:may also|also may) be interested in', plain, re.I
        ):
            break
        if re.fullmatch(r"View Comments|Terms and Privacy Policy|About the authors?", plain, re.I):
            break
        if WALL.search(plain):
            result.access_reason = "subscription_required"
            return result
        if re.match(
            r"^(?:Sign up for our daily news|Sign up to the newsletter|Related Company Profiles|"
            r"More Relevant|Privacy Preference Center|Manage Consent Preferences)",
            plain,
            re.I,
        ):
            break
        if plain == "Share" and sum(map(len, selected)) > 600:
            break
        if re.match(
            r"^(?:#+\s*)?(?:recommended|recommendations|related articles|more from|daily brief|read next|what to read next)\b",
            line,
            re.I,
        ):
            break
        if publisher_host(url) == "seekingalpha.com" and re.match(r"^#{1,6}\s+More on\b", line, re.I):
            break
        if (publisher_host(url) == "fool.com"
                and re.match(r"Should you (?:buy|invest)\b", plain, re.I)
                and re.search(r"Stock Advisor|10 best stocks|See the 10 stocks",
                              " ".join(lines[offset:offset+12]), re.I)):
            break
        if re.match(
            r"^(?:this article was written by|analyst.s disclosure|seeking alpha.s disclosure)",
            line,
            re.I,
        ):
            break
        if re.match(r"^\[continue reading\]", line, re.I):
            match = re.search(r"\]\((https?://[^)]+)\)", line)
            if match:
                result.publisher_links.append(match[1])
            continue
        if "![" in line or line.startswith(("Title:", "URL Source:", "Warning:")):
            continue
        line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line)
        line = clean(re.sub(r"^[#>*\s]+", "", line))
        if line in {
            "Go deeper with GlobalData",
            "Discover B2B Marketing That Performs",
            "Access deeper industry intelligence",
        }:
            in_ad = True
        if line == "Find out more":
            in_ad = False
            continue
        if in_ad:
            continue
        if re.fullmatch(r"Share|Copy Link|Share on (?:X|Linkedin|Facebook)", line):
            continue
        if len(line) < 100 and re.search(
            r"(?:January|February|March|April|May|June|July|August|September|October|"
            r"November|December) \d{1,2}, 20\d\d$",
            line,
        ):
            continue
        if line and not EXPAND.fullmatch(line):
            selected.append(line)
    result.candidates.append(
        Candidate("\n\n".join(selected), "reader_article", False, result.headline)
    )
    from .publisher_cleanup import clean_candidates
    return clean_candidates(result, url)


def choose_candidate(
    info: Inspection, expected_title: str | None
) -> tuple[Candidate | None, str, str]:
    if info.access_reason:
        return None, "UNAVAILABLE", info.access_reason
    if info.page_kind in {"quote", "listing"}:
        return None, "UNAVAILABLE", "non_article_target"
    if (
        expected_title
        and info.headline
        and not title_match(info.headline, expected_title)
        and not (info.canonical_article_match and info.page_kind == "article")
    ):
        return None, "UNAVAILABLE", "publisher_identity_mismatch"
    if expected_title and not info.headline and info.candidates:
        if not any(title_match(c.headline, expected_title) for c in info.candidates):
            return None, "PARTIAL", "article_identity_unknown"
    accepted = []
    for candidate in info.candidates:
        body = candidate.text
        if short_subscription_preview(body):
            info.subscription_article=True
            continue
        if re.match(r"(?:Search results for|1\.\s*News\s*[•·])", body.strip(), re.I):
            continue
        if WALL.search(body) or body.rstrip().endswith(("...", "…")):
            continue
        if info.publisher_links:
            continue
        if info.expansion_required:
            continue
        if info.page_kind == "media" and not re.search(r"transcript|逐字稿", body, re.I):
            continue
        if len(body) >= 800 and len(re.findall(r"[.!?](?:\s|$)|[。！？]", body)) >= 4:
            accepted.append(candidate)
        elif (
            candidate.structured
            and (len(body) >= 120 or (candidate.complete and candidate.method in {"wire_article_body", "ir_release_body"}))
            and (candidate.complete or re.search(r'[.!?。！？]["\u201d\u2019)]?$', body))
        ):
            if not info.expansion_required and (not info.subscription_article or candidate.complete):
                accepted.append(candidate)
    if accepted:
        # Prefer an explicit body over recall-oriented generic extraction; never the whole page.
        best = max(accepted, key=lambda c: (c.structured, c.scope_priority, len(c.text)))
        return best, "FULL" if len(best.text) >= 800 else "SHORT_FULL", "complete_article"
    if info.page_kind == "media":
        return None, "UNAVAILABLE", "unsupported_media"
    if info.subscription_article:
        return None, "PARTIAL", "subscription_required"
    if info.publisher_links:
        return None, "PARTIAL", "source_summary_only"
    if info.expansion_required:
        return None, "PARTIAL", "expand_required"
    if info.page_kind == "app_shell":
        return None, "UNAVAILABLE", "render_required"
    return (
        None,
        "PARTIAL" if info.candidates else "UNAVAILABLE",
        ("incomplete_extract" if info.candidates else "empty_extract"),
    )
