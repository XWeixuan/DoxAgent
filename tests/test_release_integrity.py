from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.content_enrichment.quality import choose_candidate, inspect_html
from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader, inspect_article
from doxagent.message_bus_v2.corporate_ir.http import Capture
from doxagent.message_bus_v2.corporate_ir.snowflake import article_html
from tests.test_corporate_ir_body_browser import article, job_record
from tests.test_cross_source_live_dedup import pipeline, input_message, capture, publications


TITLE = "Company receives final approval for the Sangdong expansion"
BW = "https://www.businesswire.com/news/home/12345/en/Approval"
IR = "https://almonty.com/approval"
HEADER = f"<html><body><h1>{TITLE}</h1>"
END = "</body></html>"


def parse(text, url):
    if url == BW:
        return choose_candidate(inspect_html(text, url, TITLE), TITLE)
    return inspect_article(text, url, TITLE)


@pytest.mark.parametrize("url,scope", [(BW, "bw-release-story"), (IR, "ewd_blog_body")])
def test_scoped_text_including_direct_tail_repetition_tables_and_non_prose_end(url, scope):
    condition = "Payment remains subject to shareholder approval."
    markup = (HEADER + f'<div id="{scope}">Opening terms<div>{condition}</div>'
              + article() + '<h4>Closing</h4>Cash <strong>will not</strong> be available<br>before May.'
              + f'<p>{condition}</p>'
              + '<table><tr><td>2027</td><td></td><td><p>37.5</p></td></tr></table>'
              + '</div><aside>Other stories</aside>' + END)
    candidate, outcome, _ = parse(markup, url)
    assert outcome == "FULL"
    assert candidate.text.startswith("Opening terms")
    assert "Cash will not be available" in candidate.text
    assert candidate.text.count(condition) == 2
    assert candidate.text.endswith("2027\t\t37.5")
    assert "Other stories" not in candidate.text


@pytest.mark.parametrize("url,scope", [(BW, "bw-release-story"), (IR, "ewd_blog_body")])
@pytest.mark.parametrize("suffix", [
    "", "<div>Closed subheading</div>Settlement is conti" + END,
    "<p>Remaining consideration is subject to",
    "<p>Remaining consideration is subject to</p></div>" + END,
    "<p>(MORE)</p></div>" + END,
    "<button>Continue reading</button></div>" + END,
    "<table><tr><td>Only the lead</td></tr></div>" + END,
])
def test_four_complete_sentences_do_not_prove_the_end(url, scope, suffix):
    assert parse(HEADER + f'<div id="{scope}">' + article() + suffix, url)[0] is None


@pytest.mark.parametrize("url", [BW, IR])
def test_related_card_without_release_is_not_a_body(url):
    card = "<article><h2>Company posts older results</h2>" + article() + "</article>"
    assert parse(HEADER + card + END, url)[0] is None


def test_alm_short_release_selected_over_long_related_card():
    story = "<p>Commercial production is running 24 hours per day. " * 3 + "Initial deliveries start in May.</p>"
    doc = HEADER + '<div id="ewd_blog_body">' + story + "</div><article>" + article() + "</article>" + END
    candidate, outcome, _ = parse(doc, IR)
    assert outcome == "SHORT_FULL" and "Initial deliveries" in candidate.text and "section" not in candidate.text


def test_explicit_more_text_in_json_ld_rejects_dom_lead():
    lead = "The investment is approved. " * 15
    doc = (HEADER + '<script type="application/ld+json">{"@type":"NewsArticle","articleBody":"'
           + lead + 'But the date has changed."}</script><div id="ewd_blog_body"><p>' + lead + "</p></div>" + END)
    assert parse(doc, IR)[0] is None


def test_hims_structured_notes_preserved_without_sidebar():
    doc = (HEADER + '<div class="post-rich-text">' + article() + '</div>'
           '<div class="legal-copy"><div class="disclaimer w-richtext">Limitations apply.</div></div>'
           '<aside>Related products</aside>' + END)
    v, _, _ = parse(doc, "https://news.hims.com/newsroom/test")
    assert v.text.endswith("Limitations apply.") and "Related products" not in v.text


def test_snowflake_ordered_primary_components_keep_material_qualifier():
    def section(text):
        return {":type": "snowflake-site/components/text", "text": text}

    url = "https://www.snowflake.com/en/news/press-releases/report/"
    model = {"canonicalLink": url, ":items": {
        "hero": {":type": "type/hero-system", "headline": {"lines": [TITLE]}},
        "columns": {"flexible_column_content_container_1": {
            ":items": {"terms": section("Approval remains conditional."),
                       "body": section("Funding has been announced. " * 8)},
            ":itemsOrder": ["body", "terms"],
        }},
    }}
    result = inspect_article(article_html(model, url), url, TITLE)[0]
    assert result.text.endswith("Approval remains conditional.")


@pytest.mark.asyncio
async def test_grammatical_feed_excerpt_uses_detail_once_or_delivers_no_body():
    job, record = job_record(raw=article())
    doc = f'<article><h1>{record.title}</h1>{article()}<p>Critical correction.</p></article>'
    http = SimpleNamespace(fetch=AsyncMock(return_value=Capture(200, record.url, doc, {}, len(doc))))
    reader = IrBodyReader(http)
    result = await reader.extract(job, record)
    assert result.succeeded and result.content.endswith("Critical correction.")
    http.fetch.assert_awaited_once()
    http.fetch.return_value = Capture(200, record.url, doc[:-12], {}, len(doc)-12)
    result = await reader.extract(job, record)
    assert not result.succeeded and not result.content


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", [False, True])
async def test_release_survives_bus_and_later_unscoped_google_update(pipeline, cut):
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker
    from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints

    repo, bus, extractor = pipeline
    live = bus.live_queue.repository
    spec = next(s for s in initial_endpoints() if s.endpoint_id == "mu.ir")
    url = "https://investors.micron.com/news/press-release/2026/new-investment"
    message = input_message(33, url, metadata={"ir_endpoint_spec": spec.model_dump(mode="json"),
                                             "provider": "corporate_ir", "ir_endpoint_id": "mu.ir"})
    doc = f'<h1>{message.title}</h1><div class="evergreen-news-body">{article()}<div>Final restriction.</div></div>'
    from doxagent.message_bus_v2.schema import UpdateActor
    bus.configure_binding(ticker="MU", source_id="corporate_ir_press_releases",
                          source_parameters={"endpoint_ids": ["mu.ir"]}, actor=UpdateActor.SYSTEM)
    if cut:
        doc = doc.partition("Final restriction.")[0] + END
        message = message.model_copy(update={"body": "Unverified source preview. " * 50})
    capture(pipeline, "corporate_ir_press_releases", message)
    hub = ContentEnrichmentHub(repo, bus, extractor=extractor)
    http = SimpleNamespace(fetch=AsyncMock(return_value=Capture(200, url, doc, {}, len(doc))), close=AsyncMock())
    hub.ir_body_reader = IrBodyReader(http)
    worker = LiveDeliveryWorker(bus)
    try:
        await hub.run_once()
        await worker.run_available()
        raw = repo.get_raw(publications(pipeline)[0][0])
        if cut:
            assert not raw.body and not repo.get_standard_for_raw(raw.raw_message_id).body
            assert not raw.metadata["media_enrichment"]["succeeded"]
            return
        assert raw.body.endswith("Final restriction.")
        assert raw.metadata["media_enrichment"]["release_scoped"]
        assert repo.get_standard_for_raw(raw.raw_message_id).body == raw.body
        capture(pipeline, "google_news_search_rss", input_message(34, "https://publisher.test/second"))
        await hub.run_once()
        row = live.deliveries("PENDING")[0]
        msg, source, binding, _ = worker._prepare(row)
        row["_publication_lookup"] = (raw, set())
        msg = msg.model_copy(update={"url": url, "body": "Longer syndicated preview. " * 150})
        protected = live.prepare_publication(bus, row, source, binding, msg)
        unverified = raw.model_copy(update={"metadata": {**raw.metadata,
            "media_enrichment": {"outcome": "FULL", "succeeded": True}}})
        # Live preparation refreshes the SQL head even on a cache hit.
        with repo.transaction() as db:
            db.execute("UPDATE raw_messages SET data_json=? WHERE raw_message_id=?",
                       (repo._json(unverified), raw.raw_message_id))
        row["_publication_lookup"] = (unverified, set())
        update = live.prepare_publication(bus, row, source, binding,
            msg.model_copy(update={"title": raw.title, "body": raw.body, "metadata": raw.metadata}))
        assert not update["unchanged"] and update["revision"] == protected["revision"]
        row["_publication_lookup"] = (unverified, set())
        missing = live.prepare_publication(bus, row, source, binding, msg.model_copy(update={
            "body": None, "metadata": {"media_enrichment": {"outcome": "UNAVAILABLE", "succeeded": False}}}))
        assert not missing["standard"].body
        with repo.transaction() as db:
            db.execute("UPDATE raw_messages SET data_json=? WHERE raw_message_id=?",
                       (repo._json(raw), raw.raw_message_id))
        assert protected["unchanged"] and protected["standard"].body == raw.body
        assert protected["raw"].metadata["v2_body_completion"] == raw.metadata["v2_body_completion"]
        corrected = msg.model_copy(update={"body": "Issuer correction. " * 90,
            "metadata": raw.metadata})
        row["_publication_lookup"] = (raw, set())
        update = live.prepare_publication(bus, row, source, binding, corrected)
        assert not update["unchanged"] and update["standard"].body.strip() == corrected.body.strip()
    finally:
        await hub.close()


def test_bw_swallowed_contacts_and_truncated_story_are_not_full():
    doc = HEADER + '<div id="bw-release-story">' + article() + (
        '<div id="bw-release-contact-1">Contacts.</div>' + END)
    assert parse(doc, BW)[0] is None


def test_paid_or_incomplete_table_must_not_pass_on_length():
    doc = HEADER + '<div id="bw-release-story">' + article() + (
        '<p>Subscribe to continue</p></div>' + END)
    assert parse(doc, BW)[0] is None


def test_ir_sized_read_rejects_a_short_transport_even_if_html_is_closed(monkeypatch):
    from http.client import HTTPResponse, IncompleteRead
    from io import BytesIO
    from doxagent.message_bus_v2.corporate_ir.http import PublicHttp

    page = (HEADER + '<div id="ewd_blog_body">' + article() + '</div>' + END).encode()
    stream = BytesIO(b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n' % (len(page) + 200) + page)
    response = HTTPResponse(SimpleNamespace(makefile=lambda *_: stream))
    response.begin()
    monkeypatch.setattr('urllib.request.build_opener', lambda *args: SimpleNamespace(
        open=lambda *args, **kwargs: response))
    with pytest.raises(IncompleteRead):
        PublicHttp._stdlib_read(IR, {})


@pytest.mark.parametrize("noise", [
    "<script>let decoy = '<div></div></body>';</script>",
    "<!-- </div></html> -->",
    "<style>.x:after{content:'</div>'}</style>",
    '<span title="</div>">Limitations</span>',
])
def test_real_scope_after_identical_intro_cannot_borrow_closing_tag(noise):
    url = "https://news.hims.com/newsroom/conditions"
    marker = '<div class="post-rich-text">'
    top = HEADER + marker + "</div>" + marker + article() + noise
    assert not parse(top + END, url)[0]
    assert parse(top + "</div><table>" + END, url)[0]


@pytest.mark.parametrize("url,scope", [(BW, "bw-release-story"), (IR, "ewd_blog_body")])
def test_release_keeps_footnotes_and_factual_asides(url, scope):
    body = (HEADER + f'<div id="{scope}">' + article()
            + '<aside>Closing requires two approvals.</aside>'
            + '<table><tr><th>Cash</th><td>$20m</td></tr></table>'
            + '<footer role="contentinfo"><nav>Links</nav><p>Amounts exclude contingent payments.</p></footer>'
            + '<aside class="related-articles">Related articles</aside>'
            + '</div><footer>Site terms</footer>' + END)
    text = parse(body, url)[0].text
    assert text.index("two approvals") < text.index("$20m") < text.index("exclude contingent")
    assert "Related articles" not in text and "Site terms" not in text and "Links" not in text


@pytest.mark.parametrize("story", [
    "<p>Commercial production will start in May</p>",
    "<p>New manufacturing site in Indianapolis, IN</p>",
    "<table><tr><th>Location</th><th>Rate</th></tr><tr><td>Seattle</td><td>2%</td></tr></table>",
])
def test_short_bounded_release_without_sentence_punctuation(story):
    ir = HEADER + '<div id="ewd_blog_body">' + story + '</div>' + END
    assert parse(ir, IR)[1] == "SHORT_FULL"
    bw = HEADER + '<div id="bw-release-story">(BUSINESS WIRE)--' + story + (
        '</div><div id="bw-release-contact-1">Contact</div>' + END)
    assert parse(bw, BW)[1] == "SHORT_FULL"
    assert not parse(bw.replace(story, story + "<p>Consideration remains subject to</p>"), BW)[0]
    assert not parse(ir.replace("</div>", ""), IR)[0]


@pytest.mark.asyncio
async def test_legacy_release_merge_drops_unverified_body_and_preserves_verified(pipeline):
    from doxagent.message_bus_v2.schema import UpdateActor
    repo, bus, _ = pipeline
    source = bus.require_source("corporate_ir_press_releases")
    binding = bus.configure_binding(ticker="MU", source_id=source.source_id,
        source_parameters={"endpoint_ids": ["mu.ir"]}, actor=UpdateActor.SYSTEM)
    url = "https://investors.micron.com/news/press-release/2026/merger"
    async def submit(text, scoped=False):
        msg = input_message(47, url, body=text, metadata={"media_enrichment": {
            "succeeded": bool(text), "release_scoped": scoped, "outcome": "FULL" if text else "UNAVAILABLE"}})
        result = await bus.accept_message(source=source, binding=binding, message=msg,
            bootstrap=False, collected_at=msg.published_at, trusted_enrichment=True)
        return repo.get_raw(result.raw_message_id)
    stale = await submit("Historical related story. " * 50)
    missing = await submit(None)
    from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope
    from doxagent.persistent_runtime_v2.message_content import prepare_message_inputs
    envelope = SourceMessageEnvelope.from_stream_item(repo.read_stream("MU", after_offset=0)[0])

    def runtime_body():
        inputs = {"mode": "REALTIME", "source": envelope.model_dump(mode="json")}
        return prepare_message_inputs(inputs, path=repo.path)["source"]["snapshot"]["body"]

    assert stale.body and not missing.body
    assert not runtime_body()
    assert not repo.get_standard_for_raw(stale.raw_message_id).body
    verified = await submit("Verified issuer statement. " * 45, True)
    again = await submit(None)
    assert again.body == verified.body and again.body.startswith("Verified")
    assert repo.get_standard_for_raw(stale.raw_message_id).body == again.body
    assert again.body in runtime_body()
    assert repo.latest_stream_offset("MU") == 1


@pytest.mark.parametrize("scoped,success", [(False, False), (True, False), (False, True)])
@pytest.mark.asyncio
async def test_release_result_ref_reuse_is_provenance_aware(pipeline, scoped, success):
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.message_bus_v2.live import LiveDeliveryWorker
    repo, bus, _ = pipeline
    sid = "corporate_ir_press_releases"
    bus.configure_binding(ticker="MU", source_id=sid,
        source_parameters={"endpoint_ids": ["mu.ir"]}, actor=UpdateActor.SYSTEM)
    url = "https://investors.micron.com/news/press-release/2026/merger"
    msg = input_message(75, url, metadata={"ir_endpoint_id": "mu.ir"})
    capture(pipeline, sid, msg)
    queue = bus.live_queue
    live = queue.repository
    def result(ok, verified):
        return msg.model_copy(update={"body": "Issuer terms apply. " * 50 if ok else None,
            "metadata": {"media_enrichment": {"succeeded": ok, "release_scoped": verified,
                "outcome": "FULL" if ok else "UNAVAILABLE"}}})
    job, = await queue.claim(1)
    await queue.finish(job, result(True, scoped))
    old = live.get(job.article_id)
    worker = LiveDeliveryWorker(bus)
    prior = worker._prepare(live.deliveries("PENDING")[0])[0]
    assert bool(prior.body) == scoped
    with repo.transaction() as db:
        db.execute("UPDATE live_articles SET state='FETCH_DUE',work_kind='content_update',"
                   "due_at='2000-01-01',attempt=0 WHERE article_key=?", (job.article_id,))
    next_job, = await queue.claim(1)
    await queue.finish(next_job, result(success, success))
    current = live.get(job.article_id)
    assert (old["result_ref"] == current["result_ref"]) == scoped
    assert bool(current["body_digest"]) == (success or scoped)
    await worker.run_available()
    raw = repo.get_raw(publications(pipeline)[0][0])
    assert bool(raw.body) == (success or scoped)
    assert repo.get_standard_for_raw(raw.raw_message_id).body == raw.body
    assert repo.latest_stream_offset("MU") == 1
