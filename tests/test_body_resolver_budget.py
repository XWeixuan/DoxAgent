"""Shared Resolver timing uses each caller's budget and real IO lifetime."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from tests.test_cross_source_live_dedup import pipeline

from doxagent.content_enrichment.budget import CURRENT, ExecutionBudget
from doxagent.content_enrichment.service import ContentEnrichmentHub


def resolver_hub(monkeypatch, resolve):
    values = {}

    def cache(key, value=None):
        if value is not None:
            values[key] = value
        return values.get(key)

    async def invoke(fn, *args):
        return fn(*args)

    hub = object.__new__(ContentEnrichmentHub)
    hub.repository = SimpleNamespace(polling=SimpleNamespace(google_url=cache))
    hub.bus = SimpleNamespace(storage=SimpleNamespace(read=invoke, call=invoke))
    hub._google_client = object()
    hub._google_slots = asyncio.Semaphore(1)
    hub._google_flights = {}
    hub._google_waiters = {}
    monkeypatch.setattr(
        "doxagent.message_bus_v2.google_news.resolve_google_news_urls", resolve
    )
    return hub


async def budgeted(hub, spent=0, wall=2):
    budget = ExecutionBudget(spent)
    token = CURRENT.set(budget)
    try:
        async with asyncio.timeout(None) as timer:
            budget.attach(timer, time.monotonic() + wall)
            return await hub._google_url("wrapper")
    finally:
        CURRENT.reset(token)


@pytest.mark.asyncio
async def test_shared_resolver_expiring_waiter_does_not_cancel_other_waiter(monkeypatch):
    started, finish, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = 0

    async def resolve(client, urls, permit):
        nonlocal calls
        calls += 1
        assert CURRENT.get() is None
        started.set()
        try:
            await finish.wait()
            return {"wrapper": "article"}
        except asyncio.CancelledError:
            cancelled.set()
            raise

    hub = resolver_hub(monkeypatch, resolve)
    first = asyncio.create_task(budgeted(hub, spent=89800))
    await asyncio.wait_for(started.wait(), 1)
    second = asyncio.create_task(budgeted(hub))
    await asyncio.sleep(0)  # Attach the second waiter to the same real flight.
    with pytest.raises(TimeoutError):
        await first
    assert not cancelled.is_set() and not second.done()
    finish.set()
    assert await asyncio.wait_for(second, 1) == "article"
    assert calls == 1
    assert not hub._google_waiters and not hub._google_flights


@pytest.mark.asyncio
async def test_resolver_permit_wait_excludes_but_does_not_reset_execution_budget(monkeypatch):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def resolve(client, urls, permit):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    hub = resolver_hub(monkeypatch, resolve)
    await hub._google_slots.acquire()
    task = asyncio.create_task(budgeted(hub, spent=89900))
    await asyncio.sleep(.15)
    assert not task.done() and not started.is_set()
    hub._google_slots.release()
    await asyncio.wait_for(started.wait(), 1)
    with pytest.raises(TimeoutError):
        await task
    await asyncio.wait_for(cancelled.wait(), 1)
    assert not hub._google_waiters


@pytest.mark.asyncio
async def test_resolver_wall_timeout_cancels_last_waiter_while_queued(monkeypatch):
    called = False

    async def resolve(client, urls, permit):
        nonlocal called
        called = True

    hub = resolver_hub(monkeypatch, resolve)
    await hub._google_slots.acquire()
    with pytest.raises(TimeoutError):
        await budgeted(hub, wall=.05)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not called
    assert not hub._google_waiters and not hub._google_flights
    hub._google_slots.release()


@pytest.mark.asyncio
async def test_explicit_google_retry_after_blocks_next_uncached_send(monkeypatch):
    from doxagent.message_bus_v2.google_news import GoogleResolutionError
    calls = []
    async def limited(client, urls, permit):
        calls.append(urls)
        raise GoogleResolutionError("get_http_429", 300)
    hub = resolver_hub(monkeypatch, limited)
    with pytest.raises(GoogleResolutionError, match="get_http_429"):
        await budgeted(hub)
    with pytest.raises(GoogleResolutionError, match="cooldown"):
        await budgeted(hub)
    assert len(calls) == 1
    assert hub._google_blocked_until - time.monotonic() > 298


@pytest.mark.asyncio
async def test_rate_limit_requeues_trigger_and_unsent_sibling_once(pipeline, monkeypatch):
    from datetime import datetime
    from tests.test_cross_source_live_dedup import capture, input_message
    from doxagent.message_bus_v2.google_news import GoogleResolutionError
    from doxagent.message_bus_v2.schema import utc_now

    repo, bus, extractor = pipeline
    hub = ContentEnrichmentHub(repo, bus, extractor=extractor)
    calls = []
    async def resolver(client, urls, permit):
        calls.append(urls[0])
        if len(calls) == 1:
            raise GoogleResolutionError("get_http_429", 60)
        return {urls[0]: "https://publisher.test/complete"}

    monkeypatch.setattr("doxagent.message_bus_v2.google_news.resolve_google_news_urls", resolver)
    try:
        for index, slug in enumerate(["trigger", "sibling"]):
            capture(pipeline, "google_news_search_rss", input_message(
                index, "https://news.google.com/rss/articles/" + slug, metadata={
                    "provider": "google_news", "language": "en", "canonical_resolution": "pending_body",
                    "identity_evidence": {"url_kind": "article"}}))
            await hub.run_once()
        assert len(calls) == 1 and not extractor.calls
        with repo.transaction() as db:
            rows = db.execute("SELECT * FROM live_articles ORDER BY first_seen_at").fetchall()
            assert len(rows) == 2
            assert "get_http_429" in rows[0]["attempts_json"]
            assert "google_url_cooldown" in rows[1]["attempts_json"]
            for row in rows:
                assert row["state"] == "FETCH_DUE" and not row["claim_token"] and not row["result_ref"]
                assert row["fetch_round"] == 0 and row["execution_spent_ms"] < 5000
                assert 59 <= (datetime.fromisoformat(row["due_at"]) - utc_now()).total_seconds() <= 65
            # Simulate expiry of the permit and the persisted due time.
            db.execute("UPDATE live_articles SET due_at=? WHERE url LIKE '%/sibling'", (utc_now().isoformat(),))
        hub._google_blocked_until = 0
        await hub.run_once()
        assert len(calls) == 2 and extractor.calls == ["https://publisher.test/complete"]
        with repo.transaction() as db:
            assert db.execute("SELECT count(*) FROM live_articles WHERE outcome='FULL'").fetchone()[0] == 1
            db.execute("UPDATE live_articles SET due_at=? WHERE state='FETCH_DUE'", (utc_now().isoformat(),))
        hub._google_blocked_until = time.monotonic()+30
        await hub.run_once()
        with repo._connect() as db:
            assert not db.execute("SELECT 1 FROM live_articles WHERE state='FETCH_DUE'").fetchone()
            assert db.execute("SELECT count(*) FROM live_articles WHERE last_error='google_url_cooldown'").fetchone()[0] == 1
        assert len(calls) == 2
    finally:
        await hub.close()


@pytest.mark.asyncio
async def test_google_cache_and_legacy_remain_free_across_wait(monkeypatch):
    import base64
    async def blocked(*args):
        raise AssertionError("no Google network request expected")
    hub = resolver_hub(monkeypatch, blocked)
    hub._google_blocked_until = time.monotonic() + 60
    hub.repository.polling.google_url("already", "https://example.org/1")
    assert await hub._google_url("already") == "https://example.org/1"
    raw = b"https://example.org/2"
    encoded = base64.urlsafe_b64encode(bytes([len(raw)]) + raw).decode()
    assert await hub._google_url("https://news.google.com/rss/articles/" + encoded) == raw.decode()


@pytest.mark.asyncio
async def test_new_limit_between_get_and_post_never_extends_itself(monkeypatch):
    from doxagent.message_bus_v2.google_news import GoogleResolutionError
    async def midway(client, urls, permit):
        async with permit():
            hub._google_blocked_until = time.monotonic()+60
            deadline.append(hub._google_blocked_until)
        async with permit():
            pytest.fail("no POST while limited")
    deadline = []
    hub = resolver_hub(monkeypatch, midway)
    with pytest.raises(GoogleResolutionError, match="cooldown"):
        await budgeted(hub)
    assert hub._google_blocked_until == deadline[0]


def test_google_retry_deadline_execution_limit_and_unrelated_status():
    from datetime import datetime, timedelta, UTC
    import httpx
    from doxagent.content_enrichment.service import _google_resume
    from doxagent.message_bus_v2.google_news import _check, GoogleResolutionError
    now = datetime.now(UTC)
    job = SimpleNamespace(source=SimpleNamespace(source_id="google_news_search_rss"), job_id="job",
                          execution_spent_ms=200, fetch_round=0, attempt_count=1,
                          prior_attempts=[], deadline_at=now+timedelta(seconds=180))
    assert _google_resume(job, SimpleNamespace(retry_after_seconds=200), now) is None
    job.execution_spent_ms=90000
    assert _google_resume(job, SimpleNamespace(retry_after_seconds=10), now) is None
    with pytest.raises(GoogleResolutionError) as err:
        _check(httpx.Response(404, headers={"Retry-After":"500"}), "get")
    assert not err.value.retry_seconds
    with pytest.raises(GoogleResolutionError) as err:
        _check(httpx.Response(429), "post")
    assert err.value.retry_seconds == 60
