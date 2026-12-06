"""Public AEM endpoints advertised by Snowflake's own press-release frontend."""
from html import escape
from urllib.parse import urljoin, urlsplit, urlunsplit

HOST = 'publish-p57963-e462109.adobeaemcloud.com'
ORIGIN = 'https://' + HOST
CONTENT = '/content/snowflake-site/global'
LISTING_MODEL_URL = ORIGIN + CONTENT + '/en/news/press-releases.model.json'
LISTING_URL = (ORIGIN + CONTENT + '/en/news/press-releases/_jcr_content/root/responsivegrid/'
               'container_copy_30927/flexible_column_cont/flexible_column_content_container_1/'
               'filterable_resources.filter.json?offset=0&pageSize=12&orderBy=customPublicationDate&sortOrder=desc')


def approved_listing_url(url):
    parsed = urlsplit(url)
    return (parsed.scheme == 'https' and parsed.hostname == HOST
            and not parsed.username and not parsed.password and parsed.port in (None, 443)
            and parsed.path.startswith(CONTENT + '/en/news/press-releases/_jcr_content/')
            and parsed.path.endswith('/filterable_resources.filter.json') and not parsed.fragment)


def listing_url_from_model(model, original_url):
    # Only the advertised search API; featured cards have different coverage.
    urls = {node.get('searchConfig', {}).get('searchApiPath') for node in components(model)
            if isinstance(node.get('searchConfig'), dict)} - {None}
    if len(urls) != 1 or not approved_listing_url(next(iter(urls))):
        raise ValueError('Snowflake model has no unique approved listing API')
    parsed = urlsplit(next(iter(urls)))
    return urlunsplit(parsed._replace(query=urlsplit(original_url).query))


def article_url(link):
    url = urljoin('https://www.snowflake.com', link)
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.username or parsed.password
            or parsed.port not in (None, 443)):
        raise ValueError('Snowflake list article path mismatch')
    if is_model_article(url) or (
        parsed.hostname == 'investors.snowflake.com'
        and parsed.path.startswith('/news/news-details/')
        and parsed.path.endswith('/default.aspx')
    ):
        return url
    raise ValueError('Snowflake list article path mismatch')


def is_model_article(url):
    parsed = urlsplit(url)
    return (parsed.hostname in {'www.snowflake.com', 'snowflake.com'}
            and parsed.path.startswith('/en/news/press-releases/'))


def model_url(article_url):
    parsed = urlsplit(article_url)
    if parsed.hostname not in {'www.snowflake.com', 'snowflake.com'} or not parsed.path.startswith('/en/news/press-releases/'):
        raise ValueError('Snowflake article URL mismatch')
    return ORIGIN + CONTENT + parsed.path.rstrip('/') + '.model.json'


def components(node):
    if not isinstance(node, dict) or 'experiencefragment' in node.get(':type', ''):
        return
    yield node
    children = node.get(':items', {})
    for key in node.get(':itemsOrder', children.keys()):
        if key not in children or 'header' in key.lower() or 'footer' in key.lower():
            continue
        yield from components(children[key])
    # AEM columns are named child components, rather than :items members.
    if 'flexible_column_content_container_1' in node:
        yield from components(node['flexible_column_content_container_1'])


def article_html(payload, article_url):
    from doxagent.content_enrichment.publisher_documents import same_article

    if payload.get('isPasswordProtected') or not same_article(payload.get('canonicalLink', ''), article_url):
        raise ValueError('Snowflake model article identity mismatch')
    nodes = list(components(payload))
    headline = next((' '.join(n.get('headline', {}).get('lines', []))
                     for n in nodes if n.get(':type', '').endswith('/hero-system')), '')
    paragraphs = [n['text'] if n.get('richText') else '<p>' + escape(n['text']) + '</p>'
                  for n in nodes if n.get(':type') == 'snowflake-site/components/text'
                  and isinstance(n.get('text'), str) and n['text'].strip()]
    if not headline or not paragraphs:
        raise ValueError('Snowflake article model body missing')
    return ('<html><head><link rel="canonical" href="' + escape(article_url, quote=True)
            + '"></head><body><article><h1>' + escape(headline) + '</h1>'
            + ''.join(paragraphs) + '</article></body></html>')
