import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from doxagent.content_enrichment.service import ContentEnrichmentHub


def hub():
    value = object.__new__(ContentEnrichmentHub)
    value.concurrency = 1
    value._last_recheck_pump = time.monotonic()
    value._outcome_task = None
    value._flush_outcomes = AsyncMock()
    value._stranded = {}
    value._materializing = set()
    value._fill_wake = asyncio.Event()
    value.live = None
    return value


async def test_cancelled_article_does_not_terminate_hub_or_starve_next_article():
    value = hub()
    stop = asyncio.Event()
    jobs = iter([['cancelled-stream'], ['healthy-article']])
    value._claim_jobs = AsyncMock(side_effect=lambda **_: next(jobs, []))
    processed = []

    async def process(job, now):
        processed.append(job)
        if job == 'cancelled-stream':
            raise asyncio.CancelledError()
        stop.set()

    value._process_guarded = process
    await asyncio.wait_for(value.run(stop, sleep_seconds=.001), timeout=2)
    assert processed == ['cancelled-stream', 'healthy-article']


async def test_parent_cancellation_still_propagates_and_cleans_active_article():
    value = hub()
    started, cleaned = asyncio.Event(), asyncio.Event()
    value._claim_jobs = AsyncMock(return_value=['in-flight'])

    async def process(job, now):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    value._process_guarded = process
    running = asyncio.create_task(value.run(asyncio.Event(), sleep_seconds=.001))
    await asyncio.wait_for(started.wait(), timeout=2)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert cleaned.is_set()
