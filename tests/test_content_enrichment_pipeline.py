from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from doxagent.content_enrichment.pipeline import ArticlePipeline
from doxagent.content_enrichment.quality import choose_candidate, inspect_html, inspect_reader
from doxagent.content_enrichment.service import ContentEnrichmentHub
from doxagent.content_enrichment.transport import DEADLINE, PublicTransport, retry_after
from doxagent.monitoring.media_enrichment import (
    DomainFetchController,
    FetchAttempt,
    MediaExtractionResult,
)
from tests.test_content_enrichment_hub import _ConcurrentExtractor, _message, _setup


@pytest.mark.asyncio
async def test_thelec_uses_verified_public_route_and_resets_context(monkeypatch):
    from doxagent.content_enrichment.extractor import SharedContentExtractor
    from doxagent.content_enrichment.transport import PUBLIC_PROXY
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
    from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
    from unittest.mock import AsyncMock

    record=MediaEnrichmentRecord('r','m','thelec_semiconductors_rss','MU','title','',
        'https://www.thelec.kr/news/articleView.html?idxno=66535')
    expected=MediaExtractionResult(record=record,content='body',diagnostics={'outcome':'FULL'})
    async def extract(value):
        assert value is record and PUBLIC_PROXY.get()==HTTP_EGRESSES['sg-standard-1']
        return expected
    reader=SharedContentExtractor()
    monkeypatch.setattr(reader,'start',AsyncMock())
    reader._session=object()
    reader._pipeline=SimpleNamespace(extract=extract)
    reader._managed_pipeline=SimpleNamespace(extract=AsyncMock(side_effect=AssertionError('wrong route')))
    token=PUBLIC_PROXY.set('previous-context')
    try:
        assert await reader.extract_version(record,'body_v2.2') is expected
        assert PUBLIC_PROXY.get()=='previous-context'
    finally:
        PUBLIC_PROXY.reset(token);reader._session=None;await reader.close()

TITLE = "Micron memory production outlook"
PARAGRAPHS = [
    "Micron announced a new manufacturing agreement with its partners. "
    "The expansion will supply the next generation of memory products.",
    "The company expects equipment installation to begin next year. "
    "Management said deliveries will follow customer qualification.",
    "Demand continues to increase across data center customers. "
    "The company is maintaining its previously announced investment schedule.",
    "The new facility will complement the existing manufacturing network. "
    "Hiring will take place as construction reaches completion.",
    "Customers will qualify the products before commercial shipment. "
    "The agreement includes engineering support and long term supply commitments.",
    "Management reiterated that timing remains subject to regulatory approval. "
    "The company plans to provide another update with its next earnings release.",
    "The release includes no change to current fiscal year guidance. "
    "Further production details will be disclosed when the facility begins operation.",
]
BODY = "\n\n".join(PARAGRAPHS)


def article(body: str = BODY) -> str:
    return (
        "<article><h1>"
        + TITLE
        + "</h1>"
        + "".join("<p>" + p + "</p>" for p in body.split("\n\n"))
        + "</article>"
    )


def test_short_jsonld_does_not_preempt_complete_body():
    html = (
        '<script type="application/ld+json">'
        + json.dumps({"@type": "NewsArticle", "articleBody": "Tiny preview."})
        + "</script>"
        + article()
    )
    candidate, outcome, _ = choose_candidate(
        inspect_html(html, "https://example.com/article", TITLE), TITLE
    )
    assert candidate and candidate.text == BODY
    assert outcome == "FULL"


@pytest.mark.parametrize(
    "gate",
    [
        "Subscribe to continue",
        "Upgrade to read this article",
        "Sign in to read",
        "A Silver or Gold subscription plan is required to access premium news articles.",
    ],
)
def test_long_gated_content_never_becomes_full(gate):
    candidate, _, reason = choose_candidate(
        inspect_html(article(BODY + "\n\n" + gate), "https://example.com/article", TITLE), TITLE
    )
    assert candidate is None
    assert reason in {"login_required", "subscription_required"}


def test_quote_page_rejected_despite_length_and_ticker():
    candidate, _, reason = choose_candidate(
        inspect_html(article(), "https://www.benzinga.com/quote/SMTK", TITLE), TITLE
    )
    assert candidate is None and reason == "non_article_target"


def test_complete_short_article_is_accepted_and_media_description_is_not():
    short = PARAGRAPHS[0] + " " + PARAGRAPHS[1]
    assert (
        choose_candidate(inspect_html(article(short), "https://example.com/news/1", TITLE), TITLE)[
            1
        ]
        == "SHORT_FULL"
    )
    assert (
        choose_candidate(inspect_html(article(short), "https://example.com/video/1", TITLE), TITLE)[
            2
        ]
        == "unsupported_media"
    )
    assert choose_candidate(
        inspect_html(article("Transcript\n\n" + BODY), "https://example.com/video/1", TITLE), TITLE
    )[0]


def test_embedded_video_does_not_reject_text_and_related_content_is_excluded():
    html = article().replace("</article>", "<video></video><aside>" + BODY + "</aside></article>")
    chosen, _, _ = choose_candidate(inspect_html(html, "https://example.com/news/1", TITLE), TITLE)
    assert chosen and chosen.text == BODY


def test_publisher_link_is_article_evidence_not_first_asset():
    html = (
        '<a href="https://cdn.jwplayer.com/previews/1">Video</a>'
        + article(PARAGRAPHS[0])
        + '<a href="https://publisher.example/articles/1">Continue Reading</a>'
    )
    info = inspect_html(html, "https://finance.yahoo.com/m/1", TITLE)
    assert info.publisher_links == ["https://publisher.example/articles/1"]
    assert choose_candidate(info, TITLE)[0] is None


def test_reader_challenge_and_coinbase_content():
    info = inspect_reader(
        "Title: Access to this page has been denied\nMarkdown Content:\nPress & Hold",
        "https://example.com/article",
        TITLE,
    )
    assert info.access_reason == "challenge_required"
    text = "# " + TITLE + "\n\nCoinbase released a product.\n\nContinue Reading\n\n" + BODY
    info = inspect_reader(text, "https://finance.yahoo.com/articles/1", TITLE)
    assert "Coinbase" in info.candidates[0].text and PARAGRAPHS[-1] in info.candidates[0].text


def test_mismatched_article_and_app_shell():
    assert (
        choose_candidate(
            inspect_html(
                article().replace(TITLE, "Apple software update details"),
                "https://example.com/news/1",
                TITLE,
            ),
            TITLE,
        )[2]
        == "publisher_identity_mismatch"
    )
    assert (
        inspect_html(
            '<div id="root"></div><script src="flutter.js"></script>',
            "https://app.moby.co/home",
            TITLE,
        ).page_kind
        == "app_shell"
    )


class Session:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    async def get(self, url, **kwargs):
        self.calls.append(url)
        return self.responses[url]


def response(url, text="", status=200, headers=None):
    return SimpleNamespace(url=url, text=text, status_code=status, headers=headers or {})


async def test_redirect_provenance_and_publisher_chain():
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    start, yahoo, original = (
        "https://finnhub.io/api/news?id=1",
        "https://finance.yahoo.com/m/1",
        "https://publisher.example/article/1",
    )
    session = Session(
        {
            start: response(start, status=302, headers={"location": yahoo}),
            yahoo: response(
                yahoo, article(PARAGRAPHS[0]) + f'<a href="{original}">Continue Reading</a>'
            ),
            original: response(original, article()),
        }
    )
    pipeline = ArticlePipeline(
        PublicTransport(session, DomainFetchController(), validate_urls=False), reader_enabled=False
    )
    record = MediaEnrichmentRecord("id", "id", "source", "MU", TITLE, "", start)
    result = await pipeline.extract(record)
    assert result.succeeded and result.final_url == original
    assert [a.status_code for a in result.attempts] == [302, 200, 200]
    assert result.diagnostics["source_chain"][0]["to_url"] == original


async def test_expired_transport_never_calls_network_and_retry_after_date():
    session = Session({})
    token = DEADLINE.set(time.monotonic() - 1)
    try:
        result = await PublicTransport(session, DomainFetchController(), validate_urls=False).fetch(
            "https://example.com/a", []
        )
        assert result.reason == "deadline_exceeded" and not session.calls
    finally:
        DEADLINE.reset(token)
    future = (datetime.now(UTC) + timedelta(seconds=30)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    assert 28 <= retry_after(future) <= 30


async def test_stale_claim_cannot_write_or_delete_replacement(tmp_path):
    repository, bus, source, binding = _setup(tmp_path)
    bus.enqueue_enrichment(
        source=source, binding=binding, message=_message(1), bootstrap=False, poll_run_id="p"
    )
    old = repository.claim_enrichment_jobs(limit=1)[0]
    with repository.transaction() as connection:
        connection.execute(
            "update content_enrichment_jobs set lease_expires_at=?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(),),
        )
    replacement = repository.claim_enrichment_jobs(limit=1)[0]
    with pytest.raises(RuntimeError, match="lease_lost"):
        repository.delete_enrichment_job(old.job_id, claim_token=old.claim_token)
    assert repository.list_enrichment_jobs()[0].claim_token == replacement.claim_token


async def test_original_url_identity_survives_enrichment_and_repeat_poll(tmp_path):
    repository, bus, source, binding = _setup(tmp_path)
    msg = _message(1).model_copy(update={"external_id": None})

    class RedirectExtractor(_ConcurrentExtractor):
        async def extract(self, record):
            return MediaExtractionResult(
                record=record, content=BODY, final_url="https://publisher.example/article/1"
            )

    bus.enqueue_enrichment(
        source=source, binding=binding, message=msg, bootstrap=False, poll_run_id="p"
    )
    await ContentEnrichmentHub(repository, bus, extractor=RedirectExtractor()).run_once()
    _, created = bus.enqueue_enrichment(
        source=source, binding=binding, message=msg, bootstrap=False, poll_run_id="again"
    )
    assert created is False
    assert len(repository.list_raw(ticker="MU")) == 1


def test_terminal_entitlement_does_not_retry_earlier_429():
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    record = MediaEnrichmentRecord("id", "id", "source", "MU", TITLE, "", "https://example.com/a")
    result = MediaExtractionResult(
        record=record,
        reason="entitlement_missing",
        http_status=200,
        attempts=(FetchAttempt("direct", record.url, status_code=429, transient_hint=True),),
    )
    assert not ContentEnrichmentHub._retryable(result)


def test_long_body_behind_expand_button_is_still_partial():
    info = inspect_html(
        article() + "<button>Continue Reading</button>", "https://example.com/a", TITLE
    )
    assert choose_candidate(info, TITLE)[2] == "expand_required"


def test_pcguide_product_expansion_is_not_article_expansion():
    widgets='<div class="deal-blocks"><article class="deal deal-block"><p>Unrelated product.</p><button>Read more</button></article></div><div class="author-in-content"><h3>About the Author</h3><p>Biography.</p></div>'
    info=inspect_html(article().replace('</article>',widgets+'</article>'),
        'https://www.pcguide.com/news/company-news/',TITLE)
    selected,outcome,_=choose_candidate(info,TITLE)
    assert outcome=='FULL'
    assert 'Unrelated product' not in selected.text and 'Biography' not in selected.text
    info=inspect_html(article()+'<button>Continue Reading</button>',
        'https://www.pcguide.com/news/company-news/',TITLE)
    assert choose_candidate(info,TITLE)[2]=='expand_required'


def test_investorshub_listing_never_runs_body_extraction(monkeypatch):
    import doxagent.content_enrichment.quality as quality
    def unexpected():
        raise AssertionError('listing must not invoke article extractor')
    monkeypatch.setattr(quality,'_default_extractor',unexpected)
    html='<div class="quote-news-item"><a href="/stock-market/NASDAQ/Micron-MU/stock-news/12345/chip-news">Micron news</a></div>'
    info=quality.inspect_html(html,'https://investorshub.advfn.com/stock-market/NASDAQ/Micron-MU/news','')
    assert info.page_kind=='listing' and not info.candidates
    info=quality.inspect_html('<title>Verify you are human</title>'+html,
        'https://investorshub.advfn.com/stock-market/NASDAQ/Micron-MU/news','')
    assert info.access_reason=='challenge_required'


def test_reader_subscription_preview_cannot_be_padded_by_recommendations():
    preview='# '+TITLE+'\nA short summary of the company news.\nRECOMMENDATIONS\n'+('Other story about unrelated events. '*25)+'\n60% off your first year\nthen billed annually at $119.99/year\nOne subscription: all access.\nAlready a subscriber?'
    info=inspect_reader(preview,'https://www.on3.com/news/article',TITLE)
    assert choose_candidate(info,TITLE)[2]=='subscription_required'
    normal='# '+TITLE+'\n'+'\n'.join(PARAGRAPHS*4)+'\nAlready a subscriber?'
    assert choose_candidate(inspect_reader(normal,'https://example.com/a',TITLE),TITLE)[1]=='FULL'
    html='<h1>'+TITLE+'</h1><article><p>'+preview.replace('\n','</p><p>')+'</p></article>'
    assert choose_candidate(inspect_html(html,'https://www.on3.com/news/article',TITLE),TITLE)[1]!='FULL'


def test_finnhub_redirect_uses_explicit_target_not_external_asset():
    info = inspect_html(
        '<script src="https://cdn.example/player.js"></script>'
        '<meta http-equiv="refresh" content="0; url=https://example.com/news/1">',
        "https://finnhub.io/api/news?id=1",
        TITLE,
    )
    assert info.publisher_links == ["https://example.com/news/1"]


def test_seeking_alpha_biography_and_disclosures_cannot_complete_truncated_body():
    page = (
        '<script type="application/ld+json">'
        '{"@type":"NewsArticle","isAccessibleForFree":"False"}</script>'
        f"<article><h1>{TITLE}</h1><ul><li>{BODY}</li></ul>"
        '<div data-test-id="content-container"><p>The semiconductor outlook depends on</p></div>'
        f'<div data-test-id="content-container"><p>{BODY}</p></div>'
        '<div data-test-id="content-container" class="paywall-full-content">'
        f"<p>{BODY}</p></div></article>"
    )
    info = inspect_html(page, "https://seekingalpha.com/article/123-memory-production", TITLE)
    assert choose_candidate(info, TITLE)[2] == "subscription_required"
    assert len(info.candidates) == 1 and info.candidates[0].text.endswith("depends on")


async def test_claim_fairness_and_old_worker_raw_write_guard(tmp_path):
    repository, bus, source, binding = _setup(tmp_path)
    for index, host in enumerate(["slow.example"] * 9 + ["fast.example"]):
        bus.enqueue_enrichment(
            source=source,
            binding=binding,
            message=_message(index).model_copy(update={"url": f"https://{host}/news/{index}"}),
            bootstrap=False,
            poll_run_id="p",
        )
    jobs = repository.claim_enrichment_jobs(limit=2)
    assert {j.message.url.split("/")[2] for j in jobs} == {"slow.example", "fast.example"}
    old = jobs[0]
    with repository.transaction() as connection:
        connection.execute(
            "update content_enrichment_jobs set lease_expires_at=? where job_id=?",
            ((datetime.now(UTC) - timedelta(seconds=1)).isoformat(), old.job_id),
        )
    replacement = repository.claim_enrichment_jobs(limit=8)
    assert any(j.job_id == old.job_id and j.claim_token != old.claim_token for j in replacement)
    with pytest.raises(RuntimeError, match="lease_lost"):
        await bus.accept_message(
            source=source,
            binding=binding,
            message=old.message,
            bootstrap=False,
            trusted_enrichment=True,
            enrichment_input=old.message,
            enrichment_claim=(old.job_id, old.claim_token),
        )
    assert repository.list_raw(ticker="MU") == []


def test_reader_keeps_article_around_ad_but_excludes_privacy_footer():
    text = (
        "# " + TITLE + "\n\n" + PARAGRAPHS[0] + "\n\n"
        "### Go deeper with GlobalData\n\nA promotional report\n\n"
        "[Find out more](https://example.com/report)\n\n" + BODY + "\n\n"
        "### Sign up for our daily news round-up!\n\nPrivacy Preference Center\n\n" + BODY
    )
    info = inspect_reader(text, "https://www.just-auto.com/news/1", TITLE)
    assert PARAGRAPHS[-1] in info.candidates[0].text
    assert "Privacy" not in info.candidates[0].text and "promotional" not in info.candidates[0].text


def test_headline_only_promotion_is_not_a_short_full_article():
    info = inspect_html(
        article("This headline only article is a sample of real-time intelligence.\n\n" + BODY),
        "https://www.benzinga.com/news/1",
        TITLE,
    )
    assert choose_candidate(info, TITLE)[2] == "headline_only_source"


def test_chartmill_reader_header_and_newsletter_link_are_not_false_failures():
    info = inspect_reader(
        "Title: " + TITLE + "\n\nMarkdown Content:\n\n" + BODY,
        "https://www.chartmill.com/news/1",
        TITLE,
    )
    assert choose_candidate(info, TITLE)[0]
    info = inspect_html(
        article() + '<a href="https://example.com/newsletter">Read More</a>',
        "https://example.com/news/1",
        TITLE,
    )
    assert choose_candidate(info, TITLE)[0]


def test_benzinga_reader_without_h1_requires_matching_source_url():
    url = 'https://www.benzinga.com/markets/options/news'
    reader = f'Title: {TITLE}\nURL Source: {url}\nMarkdown Content:\n\n{BODY}'
    chosen, _, _ = choose_candidate(inspect_reader(reader, url, TITLE), TITLE)
    assert chosen and chosen.text == BODY
    assert choose_candidate(inspect_reader(reader, url + '/other', TITLE), TITLE)[0] is None


async def test_unknown_frozen_pipeline_version_does_not_start_network():
    from doxagent.content_enrichment.extractor import SharedContentExtractor
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    extractor = SharedContentExtractor(session_factory=lambda: pytest.fail("unexpected network"))
    result = await extractor.extract_version(
        MediaEnrichmentRecord("id", "id", "s", "MU", TITLE, "", "https://example.com/a"),
        "future_version",
    )
    assert result.reason == "pipeline_version_unavailable"


async def test_public_429_can_use_reader_with_its_own_endpoint_limit():
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    url = "https://www.fool.com/investing/2026/09/10/article/"
    reader = "https://r.jina.ai/" + url
    session = Session(
        {
            url: response(url, status=429, headers={"retry-after": "30"}),
            reader: response(reader, "Title: " + TITLE + "\n\nMarkdown Content:\n\n" + BODY),
        }
    )
    result = await ArticlePipeline(
        PublicTransport(session, DomainFetchController(), validate_urls=False)
    ).extract(MediaEnrichmentRecord("id", "id", "s", "MU", TITLE, "", url))
    assert result.succeeded and session.calls == [url, reader]


def test_article_body_excludes_normal_newsletter_and_promotion_tail():
    page = article().replace(
        "</article>",
        "<h2>Sign up for our weekly news round-up!</h2><p>Marketing copy</p></article>",
    )
    chosen, _, _ = choose_candidate(inspect_html(page, "https://example.com/news/1", TITLE), TITLE)
    assert chosen and chosen.text == BODY


@pytest.mark.parametrize("page,reason", [
    ('<title>JavaScript is disabled</title><script>window.awsWafCookieDomainList=[];'
     'window.gokuProps={};</script><noscript>JavaScript is disabled</noscript>',
     'render_required'),
    ('<title>Just a moment...</title><script>window._cf_chl_opt={};</script>'
     '<script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1"></script>',
     'challenge_required'),
    ('<title>thestreet.com</title><p>Please enable JS and disable any ad blocker</p>'
     '<script src="https://geo.captcha-delivery.com/captcha.js"></script>',
     'challenge_required'),
])
def test_waf_bootstrap_is_not_wrong_article_or_paywall(page, reason):
    info = inspect_html(page, 'https://example.com/news/a', TITLE)
    assert choose_candidate(info, TITLE)[2] == reason
    assert ArticlePipeline._next(reason) not in {
        'authenticate_or_review_access', 'configure_entitled_account'
    }
    # A normal article may include security scripts; their presence alone is not a gate.
    normal = inspect_html(article() + page, 'https://example.com/a', TITLE)
    assert choose_candidate(normal, TITLE)[0]


async def test_aws_202_bootstrap_reaches_browser_and_validates_rendered_title():
    from unittest.mock import AsyncMock

    from doxagent.content_enrichment.transport import Observation
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    url = 'https://www.barchart.com/story/news/123/test'
    session = Session({url: response(url,
        '<title>JavaScript is disabled</title><script>awsWafCookieDomainList=[];gokuProps={};'
        '</script>', status=202)})
    browser = AsyncMock()
    browser.read.return_value = (Observation(url, article(), 200), {})
    result = await ArticlePipeline(
        PublicTransport(session, DomainFetchController(), validate_urls=False), browser=browser
    ).extract(MediaEnrichmentRecord('id', 'id', 's', 'MU', TITLE, '', url))
    assert result.succeeded and session.calls == [url]
    browser.read.assert_awaited_once()


def test_reader_footer_login_is_not_an_article_gate():
    text = '# ' + TITLE + '\n\n' + BODY + '\n\nView Comments\nSign in to read comments'
    info = inspect_reader(text, 'https://finance.yahoo.com/a', TITLE)
    chosen, _, _ = choose_candidate(info, TITLE)
    assert chosen and chosen.text == BODY
    wall = '# ' + TITLE + '\n\nSubscribe to read this article\n\n' + BODY
    info = inspect_reader(wall, 'https://finance.yahoo.com/a', TITLE)
    assert choose_candidate(info, TITLE)[0] is None


def test_thestreet_body_excludes_author_heading_and_names():
    page = article().replace(
        '</article>', '<h2>About the Authors</h2><p>Author biography</p></article>'
    )
    chosen, _, _ = choose_candidate(inspect_html(page, 'https://www.thestreet.com/a', TITLE), TITLE)
    assert chosen and chosen.text == BODY


async def test_public_challenge_can_use_reader_without_any_authenticated_identity():
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    url = 'https://www.benzinga.com/news/a'
    session = Session({
        url: response(url, '<title>Verify you are human</title>', status=403),
        'https://r.jina.ai/' + url: response(
            'https://r.jina.ai/' + url, '# ' + TITLE + '\n' + BODY
        ),
    })
    result = await ArticlePipeline(
        PublicTransport(session, DomainFetchController(), validate_urls=False)
    ).extract(MediaEnrichmentRecord('id', 'id', 's', 'MU', TITLE, '', url))
    assert result.succeeded and session.calls == [url, 'https://r.jina.ai/' + url]


@pytest.mark.parametrize("control", ["<button>Show more</button>", '<a href="#bio">Read more</a>'])
def test_sa_biography_expansion_does_not_block_full_article(control):
    url = "https://seekingalpha.com/article/123-test"
    page = (
        '<article><h1>' + TITLE + '</h1><div data-test-id="content-container">'
        + ''.join('<p>' + p + '</p>' for p in PARAGRAPHS)
        + '</div><div>Author biography' + control + '</div></article>'
    )
    info = inspect_html(page, url, TITLE)
    chosen, outcome, _ = choose_candidate(info, TITLE)
    assert chosen and chosen.text == BODY and outcome == "FULL"
    assert not info.expansion_required
    incomplete = page.replace(
        '</div><div>Author biography', control + '</div><div>Author biography'
    )
    assert choose_candidate(inspect_html(incomplete, url, TITLE), TITLE)[0] is None
    promotion = page.replace(
        '</div><div>Author biography',
        '<h2>More on my IG service</h2><p>Subscribe to my group.</p></div><div>Author biography',
    )
    chosen = choose_candidate(inspect_html(promotion, url, TITLE), TITLE)[0]
    assert chosen and chosen.text == BODY


@pytest.mark.parametrize("canonical_matches,summary_matches,accepted", [
    (True, True, True),
    (False, True, False),
    (True, False, False),
])
async def test_yahoo_revised_headline_requires_same_article_and_summary(
    canonical_matches, summary_matches, accepted
):
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord

    url = "https://finance.yahoo.com/markets/stocks/articles/wall-st-futures-muted-mideast-114116425.html"
    old_title = "Wall St falls as oil ticks up, yields rise ahead of US-China summit"
    new_title = "Wall Street falls as oil rebounds, Middle East tensions simmer"
    summary = (
        "By Johann M Cherian and Avinash P Sept 23 (Reuters) - Wall Street's main indexes "
        "fell on Wednesday, as crude oil prices resumed their uptrend and bond yields gained, "
        "while investors awaited a"
    )
    opening = (
        "By Avinash P and Shashwat Chauhan Sept 23 (Reuters) - Wall Street's main indexes "
        "fell on Wednesday as crude oil prices and bond yields climbed, while investors "
        "assessed the latest developments from the US-Iran talks to end the Middle East "
        "conflict ahead of the high-stakes Washington-Beijing summit."
    )
    canonical = url if canonical_matches else url.replace("114116425", "unrelated")
    html = (
        f'<link rel="canonical" href="{canonical}">'
        f"<article><h1>{new_title}</h1><p>{opening}</p>"
        + "".join(f"<p>{paragraph}</p>" for paragraph in PARAGRAPHS)
        + "</article>"
    )
    session = Session({url: response(url, html)})
    pipeline = ArticlePipeline(
        PublicTransport(session, DomainFetchController(), validate_urls=False),
        reader_enabled=False,
    )
    record = MediaEnrichmentRecord(
        "id", "id", "yahoo_finance_news", "INTC", old_title,
        summary if summary_matches else (
            "A separate technology company announced a factory expansion and a new product "
            "line after reporting quarterly earnings. Executives discussed capital spending, "
            "customer shipments, software features, and manufacturing schedules."
        ),
        url,
    )
    result = await pipeline.extract(record)
    assert result.succeeded is accepted
    if accepted:
        assert result.diagnostics["title_revision"]["article_title"] == new_title
        assert result.diagnostics["identity_match"] == "supported"
        assert len(result.content or "") >= 800
    else:
        assert result.reason == "publisher_identity_mismatch"


async def test_conditional_304_reuses_only_verified_same_url_full_body():
    from doxagent.content_enrichment.transport import REVALIDATION
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
    url = "https://example.com/news/conditional"
    captured = {}
    class ConditionalSession(Session):
        async def get(self, target, **kwargs):
            captured.update(kwargs.get("headers",{}))
            return await super().get(target, **kwargs)
    session = ConditionalSession({url:response(url,status=304)})
    cached = {"url":url,"content":BODY,"outcome":"FULL","validators":{"etag":"version1"},
              "acquired_at":"2026-10-23T10:00:00+00:00"}
    token = REVALIDATION.set(cached)
    try:
        result = await ArticlePipeline(PublicTransport(session,DomainFetchController(),validate_urls=False),
            reader_enabled=False).extract(MediaEnrichmentRecord("id","id","source","MU",TITLE,"",url))
    finally:
        REVALIDATION.reset(token)
    assert result.succeeded and result.content == BODY
    assert result.diagnostics["http_not_modified"] is True
    assert result.diagnostics["body_acquired_at"] == cached["acquired_at"]
    assert captured["If-None-Match"] == "version1"
    assert len(result.attempts) == 1


def test_apple_atom_html_link_wins_over_image_enclosure():
    from doxagent.message_bus_v2.adapters import _rss_rows
    xml = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Apple release</title><link rel="enclosure" type="image/jpeg" href="https://cdn.apple.com/photo.jpg"/><link rel="self" href="https://apple.com/feed/entry"/><link rel="alternate" type="text/html" href="https://www.apple.com/newsroom/release/"/></entry></feed>'
    row = _rss_rows(xml,"https://www.apple.com/newsroom/rss-feed.rss")[0]
    assert row["link"] == "https://www.apple.com/newsroom/release/"
    assert row["enclosures"][0]["href"].endswith("photo.jpg")
