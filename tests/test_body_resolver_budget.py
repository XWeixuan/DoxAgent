"""Shared Resolver timing uses each caller's budget and real IO lifetime."""

import asyncio
import time
from types import SimpleNamespace

import pytest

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
