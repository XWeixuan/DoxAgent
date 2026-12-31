"""Queue worker implementing enrichment before Message Bus identity and Raw persistence."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlsplit

from doxagent.content_enrichment.extractor import SharedContentExtractor
from doxagent.message_bus_v2.google_news import GoogleResolutionError
from doxagent.content_enrichment.native import native_article
from doxagent.content_enrichment.schema import EnrichmentJob, EnrichmentJobStatus
from doxagent.content_enrichment.transport import (
    DEADLINE,
    BODY_DEMAND,
    REVALIDATION,
    RESUME_STAGE,
    WORK_AGE,
    WORK_CLASS,
)
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import ContentEnrichmentMode, RawMessageInput, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.storage_lane import WriteAdmissionBusy
from doxagent.monitoring.media_enrichment import (
    FetchAttempt,
    MediaEnrichmentRecord,
    MediaExtractionResult,
    media_enrichment_metadata,
)
from doxagent.site_strategy.client import SiteAccessClient
from doxagent.site_strategy.schema import BodyOutcome
from doxagent.site_strategy.scope import source_routed

logger = logging.getLogger(__name__)


def _google_resume(job, attempt, now):
    """One delayed resolver opportunity, within the original wall and execution budgets."""
    if (job.source.source_id != "google_news_search_rss" or job.execution_spent_ms >= 90000
            or job.fetch_round >= 2 or job.attempt_count > 1
            or any(a.get("phase") == "google_url" for a in job.prior_attempts)):
        return None
    wait = attempt.retry_after_seconds
    if not wait or wait <= 0:
        return None
    spare = (job.deadline_at - now).total_seconds() - wait
    if spare <= 1:
        return None
    # Spread a burst over a few seconds, only when recovering, never before Retry-After.
    from zlib import crc32
    stagger = (crc32(job.job_id.encode()) % 1000) / 1000 * min(4, spare - 1)
    return now + timedelta(seconds=wait + stagger)


def _storage_busy(exc):
    return isinstance(exc,WriteAdmissionBusy) or isinstance(exc,sqlite3.OperationalError) and (
        (getattr(exc,'sqlite_errorcode',0)&255) in {5,6}
        or str(exc).lower() in {'database is locked','database table is locked','database is busy'})


class ExtractorLike(Protocol):
    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult: ...


class ContentEnrichmentHub:
    """One process-wide worker shared by every source and ticker."""

    def __init__(
        self,
        repository: MessageBusV2Repository,
        bus: MessageBusV2Service,
        *,
        extractor: ExtractorLike | None = None,
        concurrency: int = 8,
        retry_delay_seconds: int = 1,
        site_access_client: SiteAccessClient | None = None,
    ) -> None:
        self.repository = repository
        self.bus = bus
        self.concurrency = max(1, min(128, concurrency))
        self.retry_delay_seconds = max(0, retry_delay_seconds)
        self.extractor = extractor or SharedContentExtractor(concurrency=self.concurrency)
        self.site_access_client = site_access_client
        self._last_outbox_flush = 0.0
        self._outcome_task = None
        self._outbox_pruned_at = 0.0
        self.ir_body_reader = None
        self.defense_body_reader = None
        self.sec_body_reader = None
        self.technology_body_reader = None
        self.energy_body_reader = None
        from doxagent.message_bus_v2.execution_capacity import sized
        self._google_slots = asyncio.Semaphore(sized(4,16))
        self._google_client = None
        self._google_flights = {}
        self._google_waiters = {}
        self._stranded = {}
        self._materializing = set()
        self._fill_wake = asyncio.Event()
        from doxagent.message_bus_v2.distribution_repository import DistributionRepository

        self.distribution = DistributionRepository(repository)
        self.live = getattr(bus, "live_queue", None)
        self._legacy_claim_round = 0
        self._legacy_migrated = None
        self._legacy_marker_check_at = 0.

    async def _claim_jobs(self, *, limit, now):
        if self.live is None:
            return await self.bus.storage.call(self.repository.claim_enrichment_jobs,
                limit=limit,now=now,lease_seconds=60,allow_rechecks=False)
        if self._legacy_migrated is None or (not self._legacy_migrated and time.monotonic() >= self._legacy_marker_check_at):
            def completed():
                with self.repository._connect() as db:
                    exists = db.execute("SELECT 1 FROM sqlite_master WHERE name='live_migrations'").fetchone()
                    return bool(exists and db.execute("SELECT 1 FROM live_migrations WHERE name='legacy-body-complete'").fetchone())
            self._legacy_migrated = await self.bus.storage.read(completed)
            self._legacy_marker_check_at = time.monotonic() + 60
        if self._legacy_migrated:
            return await self.live.claim(limit)
        self._legacy_claim_round += 1
        # Frozen legacy jobs use the same BODY executor and their original
        # commit contract. Moving them to current target configuration would
        # silently alter frozen terms/admission/source semantics.
        jobs = []
        if self._legacy_claim_round % 8 == 0:
            jobs += await self._legacy_claim(limit=1, now=now, allow_rechecks=False)
        if len(jobs) < limit:
            jobs += await self.live.claim(limit-len(jobs))
        if len(jobs) < limit:
            jobs += await self._legacy_claim(limit=limit-len(jobs), now=now, allow_rechecks=False)
        return jobs

    async def _legacy_claim(self,**kwargs):
        packets=await self.bus.storage.call(self.repository.claim_enrichment_jobs,**kwargs,packets_only=True)
        return await self.bus.storage.prepare(self.repository.decode_enrichment_packets,packets)

    async def _requeue(self, job):
        if job.owner_kind != 'live_article' and job.recovery_wait_started_at:
            job=job.model_copy(update={'result':{**job.result,'first_body_recovery':{
                'started_at':job.recovery_wait_started_at.isoformat(),'retries':job.recovery_retry_count}}})
        operation = self.live.repository.defer if job.owner_kind == "live_article" else self.repository.requeue_enrichment_job
        await self.bus.storage.call(operation, job)

    async def run_once(self, *, now: datetime | None = None) -> int:
        await self._flush_outcomes(force=True)
        current = (now or utc_now()).astimezone(UTC)
        jobs = await self._claim_jobs(limit=self.concurrency,now=current)
        if not jobs:
            return 0
        await asyncio.gather(*(self._process_guarded(job, current) for job in jobs))
        await self._flush_outcomes(force=True)
        return len(jobs)

    async def _process_guarded(self, job: EnrichmentJob, now: datetime) -> None:
        if job.owner_kind == 'live_article' and job.lease_expires_at and job.lease_expires_at <= utc_now():
            await self.bus.storage.call(self.live.repository.renew,job.article_id,job.claim_token,_lane_priority=0)
        task_at = job.first_task_at or job.ready_since or job.created_at
        job = job.model_copy(update={'first_task_at': task_at, 'deadline_at': task_at + timedelta(seconds=180),
                                     'fetch_budget_seconds': 90})
        work_token = WORK_CLASS.set("recheck" if job.work_kind in {"recheck", "capability_resume"} else "backfill" if job.bootstrap else "foreground")
        age_token = WORK_AGE.set(max(0, (utc_now() - job.created_at).total_seconds()))
        demand_token = BODY_DEMAND.set({"key": f"{job.article_id or job.job_id}:{job.provider_raw_hash or 0}:{job.work_kind}",
            "ready_since": (job.ready_since or job.first_fetch_at or now).isoformat()})
        from doxagent.message_bus_v2.publisher_http import HTTP_CONTEXT
        http_token=HTTP_CONTEXT.set('body')
        from .budget import CURRENT, ExecutionBudget
        budget_token = CURRENT.set(ExecutionBudget(job.execution_spent_ms))
        budget = CURRENT.get()
        heartbeat = asyncio.create_task(self._renew(job, budget))
        async def bounded():
            seconds = max(0., (job.deadline_at - utc_now()).total_seconds())
            try:
                async with asyncio.timeout(None) as timer:
                    budget.attach(timer, time.monotonic() + seconds)
                    await self._process(job, now)
            except TimeoutError:
                budget.finish_network()
                ended = job.model_copy(update={'execution_spent_ms': budget.spent_ms})
                message = job.message.model_copy(update={'metadata': {**job.message.metadata,
                    'media_enrichment': {'succeeded': False, 'reason': 'deadline_exceeded', 'outcome': 'UNAVAILABLE',
                        'budget_limit': 'B' if budget.remaining <= .01 and utc_now() < job.deadline_at else 'TMAX'},
                    'v2_body_completion': {'network_attempted': budget.spent_ms > job.execution_spent_ms,
                        'execution_id': job.execution_id, 'completed_at': utc_now().isoformat()}}})
                await self._finalize(ended, message)
        processing = asyncio.create_task(bounded())
        try:
            await asyncio.wait({processing,heartbeat},return_when=asyncio.FIRST_COMPLETED)
            if heartbeat.done() and not heartbeat.cancelled() and heartbeat.exception():
                raise heartbeat.exception()
            await processing
        except Exception as exc:
            if isinstance(exc, RuntimeError) and str(exc) == "enrichment_lease_lost":
                logger.warning("discarded stale enrichment worker job_id=%s", job.job_id)
                return
            if _storage_busy(exc):
                logger.warning('enrichment job deferred for storage contention job_id=%s',job.job_id)
                return  # Durable claim expires; no stale result or broad worker restart.
            logger.exception(
                "content enrichment infrastructure failure job_id=%s ticker=%s source_id=%s",
                job.job_id,
                job.binding.ticker if job.binding else None,
                job.source.source_id,
            )
            raise
        finally:
            WORK_CLASS.reset(work_token)
            HTTP_CONTEXT.reset(http_token)
            WORK_AGE.reset(age_token)
            BODY_DEMAND.reset(demand_token)
            processing.cancel()
            done, pending = await asyncio.wait({processing}, timeout=5)
            if pending:
                logger.error('body cancellation incomplete; slot and owner retained job_id=%s', job.job_id)
                self._stranded[processing] = (job, heartbeat)
            else:
                heartbeat.cancel()
                await asyncio.wait({heartbeat}, timeout=2)
                if heartbeat.done() and not heartbeat.cancelled():
                    heartbeat.exception()
            for task in done:
                if not task.cancelled():
                    task.exception()
            CURRENT.reset(budget_token)
            if job.body_result_key and not pending:
                from doxagent.message_bus_v2.body_results import ArticleBodyResults

                try:
                    await self.bus.storage.call(
                        ArticleBodyResults(self.repository).release, job.body_result_key, job.execution_id)
                except (sqlite3.OperationalError,WriteAdmissionBusy) as exc:
                    if not _storage_busy(exc):
                        raise
                    logger.warning('body result release deferred job_id=%s',job.job_id)

    async def _renew(self, job: EnrichmentJob, budget=None) -> None:
        while job.claim_token:
            await asyncio.sleep(20)
            for attempt in range(3):
                try:
                    if job.owner_kind == "live_article":
                        await self.bus.storage.call(self.live.repository.renew,
                            job.article_id,job.claim_token,execution_spent_ms=budget.spent_ms if budget else None,budget_checkpoint=budget.stage_checkpoint if budget else None,fetch_round=getattr(budget,"fetch_round",job.fetch_round),_lane_priority=0)
                    else:
                        await self.bus.storage.call(self.repository.renew_enrichment_claim,
                            job.job_id,job.claim_token,execution_spent_ms=budget.spent_ms if budget else None,budget_checkpoint=budget.stage_checkpoint if budget else None, _lane_priority=0)
                    break
                except TimeoutError as exc:
                    raise RuntimeError('enrichment_lease_lost') from exc
                except (sqlite3.OperationalError,WriteAdmissionBusy) as exc:
                    if not _storage_busy(exc):
                        raise
                    if attempt==2:
                        logger.warning('body lease renewal awaiting storage job_id=%s',job.job_id)
                        break
                    await asyncio.sleep((.5,1)[attempt])

    async def _materialize_and_process(self, claim):
        key, revision, token = claim
        marker = (key, str(revision), token)
        self.live.active_claims.add(marker)
        try:
            await self._run_claim(claim)
        finally:
            self.live.active_claims.discard(marker)

    async def _run_claim(self, claim):
        key, revision, token = claim
        async def renew():
            while True:
                await asyncio.sleep(20)
                await self.bus.storage.call(self.live.repository.renew,key,token,_lane_priority=0)
        pulse = asyncio.create_task(renew())
        try:
            job = await self.live.materialize(claim)
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
            self._materializing.discard(asyncio.current_task())
            self._fill_wake.set()
        if job is not None:
            await self._process_guarded(job, utc_now())

    async def run(self, stop: asyncio.Event, *, sleep_seconds: float = 0.25) -> None:
        """Keep free slots occupied without waiting for the slowest member of a batch."""
        active: set[asyncio.Task[None]] = set()
        try:
            while not stop.is_set():
                if self._outcome_task is None or self._outcome_task.done():
                    if self._outcome_task is not None:
                        self._outcome_task.result()
                    self._outcome_task = asyncio.create_task(self._flush_outcomes())
                finished = {task for task in active if task.done()}
                for task in finished:
                    try:task.result()
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                        # A curl stream child can be cancelled independently of
                        # the hub. Keep other work alive; its durable claim is
                        # reclaimed through the existing lease-expiry path.
                        logger.warning("isolated body task cancelled; claim recovers on lease expiry")
                    except Exception:
                        logger.exception("isolated body task failed; other article work continues")
                active -= finished
                for task in tuple(self._stranded):
                    if task.done():
                        if not task.cancelled():
                            task.exception()
                        _, pulse = self._stranded.pop(task)
                        pulse.cancel()
                        await asyncio.wait({pulse}, timeout=2)
                        if pulse.done() and not pulse.cancelled():
                            pulse.exception()
                self._fill_wake.clear()
                if len(active) + len(self._stranded) < self.concurrency:
                    now = utc_now()
                    try:
                        free = self.concurrency-len(active)-len(self._stranded)
                        material_free = max(0, 16-len(self._materializing))
                        if self.live and self._legacy_migrated is None:
                            await self._claim_jobs(limit=0,now=now)
                        if self.live and self._legacy_migrated and material_free:
                            claims = await self.live._claim(limit=min(free, material_free))
                            for claim in claims:
                                task = asyncio.create_task(self._materialize_and_process(claim))
                                self._materializing.add(task)
                                active.add(task)
                            jobs = []
                        else:
                            jobs = await self._claim_jobs(limit=min(free,material_free),now=now) if material_free else []
                    except (sqlite3.OperationalError, WriteAdmissionBusy) as exc:
                        if not _storage_busy(exc):
                            raise
                        jobs = []
                        await asyncio.sleep(1)
                    active.update(
                        asyncio.create_task(self._process_guarded(job, now)) for job in jobs
                    )
                try:
                    if active:
                        signal = asyncio.create_task(self._fill_wake.wait())
                        try:
                            await asyncio.wait((*active,signal), timeout=sleep_seconds, return_when=asyncio.FIRST_COMPLETED)
                        finally:
                            signal.cancel()
                            await asyncio.gather(signal,return_exceptions=True)
                    else:
                        await asyncio.wait_for(stop.wait(), timeout=sleep_seconds)
                except TimeoutError:
                    pass
        finally:
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

    async def close(self) -> None:
        if self._outcome_task is not None:
            self._outcome_task.cancel()
            await asyncio.gather(self._outcome_task, return_exceptions=True)
        if self._google_client is not None:
            await self._google_client.aclose()
        for task in self._google_flights.values():
            task.cancel()
        await asyncio.gather(*self._google_flights.values(), return_exceptions=True)
        if self.sec_body_reader is not None:
            await self.sec_body_reader.close()
        if self.energy_body_reader is not None:
            await self.energy_body_reader.close()
        if self.technology_body_reader is not None:
            await self.technology_body_reader.close()
        if self.defense_body_reader is not None:
            await self.defense_body_reader.close()
        if self.ir_body_reader is not None:
            await self.ir_body_reader.close()
        close = getattr(self.extractor, "close", None)
        if close is not None:
            await close()

        await self.bus.storage.close()

    async def _google_url(self, wrapper):
        """Shared resolution; each waiter owns B/T, only the last can cancel IO."""
        from .budget import CURRENT
        cached = await self.bus.storage.read(self.repository.polling.google_url, wrapper)
        if cached:
            return cached
        task = self._google_flights.get(wrapper)
        if task is None:
            span = {'started_event':asyncio.Event(),'ended_event':asyncio.Event()}

            async def resolve_shared():
                import httpx
                from doxagent.message_bus_v2.google_news import resolve_google_news_urls
                existing=await self.bus.storage.read(self.repository.polling.google_url,wrapper)
                if existing:
                    return existing
                if self._google_client is None:
                    # Keep wrapper resolution off all three RSS exits. One client,
                    # no route switch or replay on publisher limits.
                    from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
                    self._google_client = httpx.AsyncClient(
                        proxy=HTTP_EGRESSES["tr-standard-1"], timeout=8, trust_env=False)
                def check_limit():
                    remaining = getattr(self, "_google_blocked_until", 0) - time.monotonic()
                    if remaining > 0:
                        raise GoogleResolutionError("cooldown", remaining)

                @asynccontextmanager
                async def permit():
                    # Another flight can be limited between our GET and POST.
                    check_limit()
                    yield

                async with self._google_slots,asyncio.timeout(20):
                    if getattr(self, "_google_blocked_until", 0) > time.monotonic():
                        from doxagent.message_bus_v2.google_news import local_target
                        if local := local_target(wrapper):
                            return local
                        check_limit()
                    span['started']=time.monotonic()
                    span['started_event'].set()
                    try:
                        try:
                            values = await resolve_google_news_urls(self._google_client, [wrapper], permit)
                        except GoogleResolutionError as exc:
                            if exc.retry_seconds and str(exc) != "google_url_cooldown":
                                self._google_blocked_until = max(
                                    getattr(self, "_google_blocked_until", 0),
                                    time.monotonic() + exc.retry_seconds,
                                )
                            raise
                    finally:
                        span['ended']=time.monotonic()
                        span['ended_event'].set()
                target=values.get(wrapper)
                if not target or target==wrapper:
                    raise ValueError('google_url_resolution_failed')
                return await self.bus.storage.call(self.repository.polling.google_url,wrapper,target)

            async def resolve():
                # The shared flight must not inherit the first waiter's budget.
                token=CURRENT.set(None)
                try:
                    return await resolve_shared()
                finally:
                    CURRENT.reset(token)
            task=asyncio.create_task(resolve())
            task.body_execution_span=span
            self._google_flights[wrapper]=task
            def remove(done):
                if self._google_flights.get(wrapper) is done:
                    self._google_flights.pop(wrapper,None)
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(remove)
        self._google_waiters[task]=self._google_waiters.get(task,0)+1
        budget=CURRENT.get()
        entered=time.monotonic()
        span=task.body_execution_span

        async def phase(event):
            waiting=asyncio.create_task(event.wait())
            try:
                await asyncio.wait({task,waiting},return_when=asyncio.FIRST_COMPLETED)
            finally:
                waiting.cancel()
                await asyncio.gather(waiting,return_exceptions=True)
        try:
            if budget is None:
                return await asyncio.shield(task)
            with budget.waiting():
                await phase(span['started_event'])
                if 'started' in span:
                    budget.charge(max(0.,min(span.get('ended',time.monotonic()),time.monotonic())-max(entered,span['started'])))
            if 'started' in span and not span['ended_event'].is_set():
                with budget.executing(max(0.,20-(time.monotonic()-span['started'])),'resolver'):
                    await phase(span['ended_event'])  # B timer runs only during actual resolution.
            with budget.waiting():
                return await asyncio.shield(task)  # Cache commit waits count only toward Tmax.
        finally:
            count=self._google_waiters[task]-1
            if count:
                self._google_waiters[task]=count
            else:
                self._google_waiters.pop(task,None)
                if not task.done():
                    task.cancel()

    @source_routed
    async def _process(self, job: EnrichmentJob, now: datetime) -> None:
        from doxagent.message_bus_v2.admission import evaluate_admission

        if job.source.content_language and not (job.message.metadata.get('language') or job.message.metadata.get('identity_evidence',{}).get('language')):
            message = job.message.model_copy(update={'metadata': {
                **job.message.metadata, 'language': job.source.content_language.strip().lower()}})
            job = job.model_copy(update={'message': message})

        from doxagent.message_bus_v2.deduplication import article_identity
        job = job.model_copy(update={'message': article_identity(job.message, job.source.source_id)})
        reason = (
            None
            if job.owner_kind in {"distribution_article", "live_article"}
            else evaluate_admission(
                job.message.published_at,
                job.message.admission_context,
                now,
                job.message.publication_time_basis,
            )
        )
        if reason and job.binding and not job.known_article_raw_id:
            await self.bus.storage.call(
                self.repository.record_admission,
                job.message,
                reason,
                "ENRICHMENT_DEQUEUE",
                job.binding.binding_id,
            )
            await self.bus.storage.call(
                self.repository.delete_enrichment_job, job.job_id, claim_token=job.claim_token
            )
            return
        generic_url = job.message.metadata.get("identity_evidence", {}).get("url_kind") == "generic"
        native = native_article(job.message)
        native_event = (
            job.source.adapter_ref == "builtin:energy_public@1"
            and job.source.source_id == "nrc_event_notifications"
        )
        if job.source.content_enrichment_mode is ContentEnrichmentMode.SKIP or (
            generic_url and not native and not native_event
        ):
            metadata = dict(job.message.metadata)
            metadata["media_enrichment"] = {
                "status": "skipped",
                "succeeded": False,
                "reason": "non_article_url" if generic_url else "source_blacklist",
                "attempted_at": now.isoformat(),
                "attempts": [],
            }
            await self._finalize(job, job.message.model_copy(update={"metadata": metadata}))
            return

        fallback = job.message.fallback_body
        record = MediaEnrichmentRecord(
            standard_message_id=job.job_id,
            raw_message_id=job.job_id,
            source_id=job.source.source_id,
            ticker=job.binding.ticker if job.binding else None,
            title=job.message.title,
            body=fallback,
            url=job.message.url,
            raw_url=job.message.url,
            source_name=(
                job.message.publisher_name or job.message.source or job.source.display_name
            ),
        )
        from doxagent.message_bus_v2.body_results import ArticleBodyResults

        body_results = ArticleBodyResults(self.repository)
        cached = None
        reused = False
        if job.owner_kind == "live_article" and job.result.get("live_cached"):
            cached, reused = job.result["live_cached"], True
        elif job.owner_kind == "live_article" and job.result.get("live_revalidation"):
            cached = job.result["live_revalidation"]
        if job.body_result_key:
            cached, reused, acquired = await self.bus.storage.call(
                body_results.prepare, job.body_result_key, job.execution_id, job.message
            )
            if not acquired and not reused:
                await self._requeue(job.model_copy(update={
                    "status": EnrichmentJobStatus.RETRY_WAIT,
                    "attempt_count": max(0, job.attempt_count - 1),
                    "not_before": utc_now() + timedelta(seconds=1), "lease_expires_at": None,
                }))
                return
        release = job.source.source_id in {"corporate_ir_press_releases", "businesswire_massive"}
        if release and cached and not cached.get("diagnostics", {}).get("release_scoped"):
            # A pre-fix FULL (including its conditional validators) can be a related card.
            cached, reused = None, False
        revalidation_token = REVALIDATION.set(cached if not reused else None)
        continuation = next(
            (
                a.get("phase")
                for a in reversed(job.prior_attempts)
                if a.get("reason") in {"site_budget_deferred", "site_recovery_pending", "storage_unavailable"}
            ),
            None,
        )
        continuation_token = RESUME_STAGE.set(continuation)
        try:
            # Google handoff and native URL variants use the existing canonical reservation.
            if job.owner_kind == 'live_article' and job.source.source_id != 'google_news_search_rss':
                from doxagent.message_bus_v2 import google_handoff
                if job.source.source_id == google_handoff.native_source_id(job.message.url):
                    normalized = google_handoff.canonical_url(job.message.url)
                    if normalized != job.message.url:
                        message = job.message.model_copy(update={'url':normalized,
                            'raw_url':job.message.raw_url or job.message.url})
                        if await self.bus.storage.call(self.live.repository.reserve_resolved, job, message, _lane_priority=0):
                            return
                        job = job.model_copy(update={'message':message})
                        record = replace(record, url=normalized)
            if job.source.source_id == 'google_news_search_rss' and job.owner_kind == 'live_article':
                target = await self._google_url(job.message.url) if job.message.metadata.get('canonical_resolution') == 'pending_body' else job.message.url
                domains = job.message.metadata.get('allowed_publisher_domains', [])
                host = (urlsplit(target).hostname or '').removeprefix('www.').lower()
                if domains and not any(host == d or host.endswith('.' + d) for d in domains):
                    raise ValueError('domain_constraint_unresolved')
                if job.work_kind == 'new_article':
                    from doxagent.message_bus_v2 import google_handoff
                    if google_handoff.native_source_id(target):
                        handoff = await self.bus.storage.prepare(google_handoff.prepare, self.live.repository, job, target)
                        if handoff and await self.bus.storage.call(google_handoff.commit, self.live.repository, job, handoff, _lane_priority=0):
                            return
                message = job.message.model_copy(update={'url': target, 'raw_url': job.message.raw_url or job.message.url,
                    'metadata': {**job.message.metadata, 'canonical_resolution': 'resolved'}})
                if job.work_kind == 'new_article' and await self.bus.storage.call(
                    self.live.repository.reserve_resolved, job, message, _lane_priority=0):
                    return
                record = replace(record, url=target, raw_url=message.raw_url)
                if not reused:
                    alias = await self.bus.storage.read(self.live.resolved_reuse, message, job.source.source_id, target)
                    if alias:
                        cached, reused = alias, True
            seconds = (job.deadline_at - max(now, utc_now())).total_seconds()
            if job.execution_spent_ms >= 90000:
                seconds = 0
            # Queue lateness is an SLO breach, not evidence the article cannot
            # be downloaded. Its original publication/admission proof survives.
            queue_expired = False
            if not reused and job.claim_token and not queue_expired and job.owner_kind != "live_article":
                job = await self.bus.storage.call(self.repository.start_enrichment_fetch,job)
                seconds = min((job.deadline_at-utc_now()).total_seconds(), max(0, 90-job.execution_spent_ms/1000))
            if queue_expired:
                seconds = 0
            if not reused and not native and job.owner_kind=='live_article':
                if job.fetch_round>=2:
                    seconds=0
                elif seconds>0:
                    job = job.model_copy(update={"fetch_round": job.fetch_round + 1})
                    from .budget import CURRENT
                    if budget := CURRENT.get():
                        budget.fetch_round = job.fetch_round
            if reused:
                result = MediaExtractionResult(
                    record=record, content=cached["content"], final_url=cached.get("final_url"),
                    extraction_method="article_body_cache",
                    diagnostics={**cached.get("diagnostics", {}), "site_access_trace": [],
                                 "reused_from_execution_id": cached.get("execution_id"),
                                 "body_acquired_at": cached.get("acquired_at")},
                )
            elif job.source.source_id == "corporate_ir_press_releases" and seconds > 0:
                from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader

                if self.ir_body_reader is None:
                    self.ir_body_reader = IrBodyReader()
                async with asyncio.timeout(max(.001, (job.deadline_at-utc_now()).total_seconds())):
                    result = await self.ir_body_reader.extract(job,record)
            elif job.source.adapter_ref == "builtin:defense_public@1" and seconds > 0:
                from doxagent.message_bus_v2.defense_body import DefenseBodyReader

                if self.defense_body_reader is None:
                    self.defense_body_reader = DefenseBodyReader()
                async with asyncio.timeout(max(.001, (job.deadline_at-utc_now()).total_seconds())):
                    result = await self.defense_body_reader.extract(job, record)
            elif job.source.adapter_ref == "builtin:sec_edgar@1" and seconds > 0:
                from doxagent.message_bus_v2.sec_edgar.body import SecBodyReader

                if self.sec_body_reader is None:
                    self.sec_body_reader = SecBodyReader()
                async with asyncio.timeout(max(.001, (job.deadline_at-utc_now()).total_seconds())):
                    result = await self.sec_body_reader.extract(job, record)
            elif job.source.adapter_ref == "builtin:energy_public@1" and seconds > 0:
                from doxagent.message_bus_v2.energy_body import EnergyBodyReader
                from doxagent.message_bus_v2.technology_body import TechnologyBodyReader

                if self.technology_body_reader is None:
                    self.technology_body_reader = TechnologyBodyReader()
                if self.energy_body_reader is None:
                    self.energy_body_reader = EnergyBodyReader(self.technology_body_reader.http)
                async with asyncio.timeout(max(.001, (job.deadline_at-utc_now()).total_seconds())):
                    result = await self.energy_body_reader.extract(job, record)
            elif job.source.adapter_ref in {"builtin:technology_public@1", "builtin:thefly_public@1"} and seconds > 0:
                from doxagent.message_bus_v2.technology_body import TechnologyBodyReader

                if self.technology_body_reader is None:
                    self.technology_body_reader = TechnologyBodyReader()
                async with asyncio.timeout(max(.001, (job.deadline_at-utc_now()).total_seconds())):
                    result = await self.technology_body_reader.extract(job, record)
            elif native:
                result = MediaExtractionResult(
                    record=record,
                    content=native.text,
                    final_url=record.url,
                    extraction_method=native.method,
                    diagnostics={
                        "outcome": "FULL" if len(native.text) >= 800 and native.method != 'native_provider_flash' else "SHORT_FULL",
                        "stage": "validate",
                        "body_source": "provider_article_api",
                        "identity_match": "provider_article_id",
                        "candidate_summary": [native.summary()],
                    },
                )
            elif seconds <= 0 or (job.owner_kind!='live_article' and job.attempt_count > 2):
                result = MediaExtractionResult(
                    record=record,
                    reason="deadline_exceeded" if seconds <= 0 else "attempt_limit_exceeded",
                    diagnostics={
                        "outcome": "UNAVAILABLE",
                        "stage": "intake",
                        "budget_exhausted": True,
                    },
                )
            else:
                token = DEADLINE.set(time.monotonic() + max(0., (job.deadline_at-utc_now()).total_seconds()))
                try:
                    async with asyncio.timeout(max(.001, (job.deadline_at-utc_now()).total_seconds())):
                        if (job.message.metadata.get("canonical_resolution") == "pending_body"
                                and not (job.owner_kind == "live_article"
                                         and job.source.source_id == "google_news_search_rss")):
                            target = await self._google_url(job.message.url)
                            domains = job.message.metadata.get("allowed_publisher_domains", [])
                            host = (urlsplit(target).hostname or "").removeprefix("www.").lower()
                            if domains and not any(
                                host == d or host.endswith("." + d) for d in domains
                            ):
                                raise ValueError("domain_constraint_unresolved")
                            record = replace(record, url=target)
                            if job.owner_kind == 'live_article' and job.work_kind == 'new_article':
                                joined = await self.bus.storage.call(self.live.repository.reserve_resolved,
                                    job,job.message.model_copy(update={'url':target}),_lane_priority=0)
                                if joined:
                                    return
                            alias_body = await self.bus.storage.read(
                                self.live.resolved_reuse if job.owner_kind=='live_article' and job.work_kind=='new_article'
                                else body_results.resolved_reuse,job.message,job.source.source_id,target)
                        else:
                            alias_body = None
                        if alias_body:
                            result = MediaExtractionResult(record=record, content=alias_body['content'],
                                final_url=target, extraction_method='resolved_article_cache',
                                diagnostics={**alias_body.get('diagnostics', {}), 'site_access_trace': [],
                                    'reused_from_execution_id': alias_body.get('execution_id'),
                                    'body_acquired_at': alias_body.get('acquired_at')})
                        elif isinstance(self.extractor, SharedContentExtractor):
                            result = await self.extractor.extract_version(
                                record, job.pipeline_version
                            )
                        else:
                            result = await self.extractor.extract(record)
                finally:
                    DEADLINE.reset(token)
        except TimeoutError:
            transport_timeout = (
                job.source.adapter_ref
                in {
                    "builtin:defense_public@1",
                    "builtin:sec_edgar@1",
                    "builtin:technology_public@1",
                    "builtin:energy_public@1",
                }
                and utc_now() < job.deadline_at
            )
            result = MediaExtractionResult(
                record=record,
                reason="transport_timeout" if transport_timeout else "deadline_exceeded",
                diagnostics={"outcome": "UNAVAILABLE", "stage": "fetch",
                             "budget_exhausted": not transport_timeout},
            )
        except GoogleResolutionError as exc:
            from doxagent.monitoring.media_enrichment import FetchAttempt
            code = str(exc)
            status = int(code[-3:]) if "_http_" in code else None
            result = MediaExtractionResult(record=record, reason=code,
                attempts=(FetchAttempt("google_url", job.message.url, reason=code,
                                       status_code=status, retry_after_seconds=exc.retry_seconds),),
                diagnostics={"outcome": "UNAVAILABLE", "stage": "google_url"})
        except Exception as exc:
            logger.exception("body extraction failed job_id=%s source_id=%s", job.job_id, job.source.source_id)
            result = MediaExtractionResult(
                record=record,
                reason=(
                    str(exc)
                    if str(exc) in {"google_url_resolution_failed", "domain_constraint_unresolved"}
                    else type(exc).__name__.lower()
                ),
            )
        finally:
            REVALIDATION.reset(revalidation_token)
            RESUME_STAGE.reset(continuation_token)

        from .budget import CURRENT
        if CURRENT.get():
            CURRENT.get().finish_network()
        finished_at = utc_now()
        from .budget import CURRENT
        budget = CURRENT.get()
        spent = (budget.spent_ms if budget else job.execution_spent_ms + sum(int(a.latency_ms or 0) for a in result.attempts))
        job = job.model_copy(update={'execution_spent_ms': spent})
        if release and result.succeeded:
            result.diagnostics["release_scoped"] = True
        capability_wait = False
        if job.owner_kind != "live_article":
            await self.bus.storage.call(self.repository.record_enrichment_execution,
                job, result, started_at=now, reused=reused)
        attempts = [*job.prior_attempts, *(item.to_payload() for item in result.attempts)]
        if result.attempts and result.attempts[-1].phase == "google_url":
            retry_at = _google_resume(job, result.attempts[-1], finished_at)
            if retry_at:
                await self._requeue(job.model_copy(update={
                    "status": EnrichmentJobStatus.RETRY_WAIT, "not_before": retry_at,
                    "lease_expires_at": None, "prior_attempts": attempts, "updated_at": finished_at,
                }))
                return
        recovery_pending = not result.succeeded and result.reason == 'site_recovery_pending'
        recovery_ended = False
        if recovery_pending:
            began = job.recovery_wait_started_at or finished_at
            delay = max((a.retry_after_seconds for a in result.attempts
                if a.reason == 'site_recovery_pending' and a.retry_after_seconds is not None
                and a.retry_after_seconds >= 0), default=5)
            retry_at = finished_at + timedelta(seconds=max(.05,delay))
            until = min(began + timedelta(seconds=15), job.deadline_at)
            recovery_ended = job.recovery_retry_count >= 1 or retry_at >= until
            job = job.model_copy(update={'recovery_wait_started_at':began,
                'recovery_retry_count':job.recovery_retry_count+int(not recovery_ended)})
            result.diagnostics['recovery_wait_exhausted'] = recovery_ended
        if not capability_wait and not recovery_ended and not result.succeeded and result.reason in {"storage_unavailable", "site_recovery_pending", "site_budget_deferred", "domain_cooldown"}:
            delay = max((item.retry_after_seconds for item in result.attempts
                         if item.reason == result.reason and item.retry_after_seconds is not None
                         and item.retry_after_seconds >= 0), default=1 if result.reason == 'site_budget_deferred' else 5)
            not_before = finished_at + timedelta(seconds=max(.05,delay) if result.reason in {"site_budget_deferred","site_recovery_pending"} else max(5,delay))
            if not_before < job.deadline_at and job.execution_spent_ms < 90000:
                await self._requeue(
                    job.model_copy(
                        update={
                            "status": EnrichmentJobStatus.RETRY_WAIT,
                            "attempt_count": max(0, job.attempt_count - 1),
                            "fetch_round": max(0, job.fetch_round - 1),
                            "prior_attempts": attempts,
                            "not_before": not_before,
                            "lease_expires_at": None,
                            "updated_at": finished_at,
                        }
                    ),
                )
                return
        if (
            not capability_wait and not recovery_ended and not result.succeeded
            and job.source.source_id != 'google_news_search_rss'
            and (job.fetch_round == 1 if job.owner_kind=='live_article' else job.attempt_count == 1)
            and self._retryable(result)
            and finished_at < job.deadline_at
        ):
            retry_after = self._retry_after(result.attempts)
            not_before = finished_at + timedelta(seconds=retry_after)
            if not_before < job.deadline_at and job.execution_spent_ms < 90000:
                requeued = job.model_copy(
                    update={
                        "status": EnrichmentJobStatus.RETRY_WAIT,
                        "prior_attempts": attempts,
                        "not_before": not_before,
                        "lease_expires_at": None,
                        "updated_at": finished_at,
                    }
                )
                await self._requeue(requeued)
                return

        if job.body_result_key and not reused:
            stored_result = await self.bus.storage.call(
                body_results.finish, job.body_result_key, job.execution_id, job.message, result
            )
            if result.succeeded and stored_result and stored_result.get("acquired_at"):
                result.diagnostics["body_acquired_at"] = stored_result["acquired_at"]
        if not result.succeeded and (result.reason == 'deadline_exceeded' or job.execution_spent_ms >= 90000 or finished_at >= job.deadline_at):
            result.diagnostics['budget_limit'] = 'B' if job.execution_spent_ms >= 89990 and finished_at < job.deadline_at else 'TMAX'
        metadata = media_enrichment_metadata(job.message.metadata, result)
        enrichment = dict(metadata.get("media_enrichment", {}))
        enrichment["attempts"] = attempts
        enrichment["queue_attempt_count"] = job.attempt_count
        enrichment.setdefault("pipeline_version", job.pipeline_version or "legacy")
        enrichment.setdefault("reason_code", result.reason)
        enrichment.setdefault("outcome", "FULL" if result.succeeded else "UNAVAILABLE")
        if result.succeeded:
            enrichment.setdefault("body_acquired_at",finished_at.isoformat())
        failure_index = enrichment.get("failure_attempt_id")
        if isinstance(failure_index, int):
            enrichment["failure_attempt_id"] = len(job.prior_attempts) + failure_index
        metadata["media_enrichment"] = enrichment
        metadata["v2_body_completion"] = {
            "attempt_id": job.execution_id,
            "execution_id": job.execution_id,
            "logical_job_id": job.job_id,
            "network_attempted": not reused and any(
                a.reason not in {"site_budget_deferred", "site_recovery_pending", "storage_unavailable", "domain_cooldown", "google_url_cooldown"}
                for a in result.attempts
            ),
            "reused_from_execution_id": cached.get("execution_id") if reused else None,
            "started_at": now.isoformat(),
            "completed_at": finished_at.isoformat(),
            "succeeded": result.succeeded,
            "reason": result.reason,
            "attempt_count": job.attempt_count,
        }
        final_url = result.final_url or result.record.url or job.message.url
        publisher = job.message.publisher_name or job.message.source or job.source.display_name
        publication_updates: dict[str, object] = {}
        stamp = result.diagnostics.get("publisher_published_at")
        public_defense = job.source.adapter_ref in {
            "builtin:defense_public@1",
            "builtin:technology_public@1",
            "builtin:energy_public@1",
        }
        if (
            (job.source.source_id in {
                "investorshub_ticker_news", "investing_ticker_news", "corporate_ir_press_releases", "yahoo_finance_news"
            } or public_defense)
            and (
                job.message.publication_time_basis == "DATE"
                or (public_defense and job.message.publication_time_basis == "UNKNOWN_FIRST_SEEN")
                or job.source.source_id == "investing_ticker_news"
                or (job.source.source_id == 'yahoo_finance_news'
                    and job.message.publication_time_basis in {'RELATIVE', 'UNKNOWN_FIRST_SEEN'})
            )
            and result.succeeded
            and isinstance(stamp, str)
        ):
            try:
                exact = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                if exact.tzinfo is not None:
                    publication_updates = {
                        "published_at": exact.astimezone(UTC),
                        "publication_time_basis": "EXACT",
                    }
                    metadata['publication_time_precision'] = 'second'
            except ValueError:
                pass
        message = job.message.model_copy(
            update={
                **({"title": result.diagnostics["generated_title"]}
                   if result.succeeded and job.source.adapter_ref == "builtin:sec_edgar@1"
                   and result.diagnostics.get("generated_title") else {}),
                "body": result.content if result.succeeded else job.message.body,
                **({"title": result.diagnostics["publisher_title"]}
                   if result.succeeded and job.source.adapter_ref == "builtin:technology_public@1"
                   and result.diagnostics.get("publisher_title") else {}),
                "source": publisher,
                "publisher_name": publisher,
                "url": final_url,
                "metadata": metadata,
                **publication_updates,
            }
        )
        await self._finalize(job, message)

    async def _finalize(self, job: EnrichmentJob, message: RawMessageInput) -> None:
        if (job.source.source_id in {"corporate_ir_press_releases", "businesswire_massive"}
                and message.body and not message.metadata.get("media_enrichment", {}).get("release_scoped")):
            # Covers timeout/skip paths as well as normal extraction failures.
            message = message.model_copy(update={"body": None})
        from .budget import CURRENT
        if CURRENT.get():
            CURRENT.get().finish_network()
        if job.owner_kind == "live_article":
            await self.live.finish(job, message,self._outcome_payload(job,message))
            return
        from doxagent.source_maintenance.signals import body

        if (
            (
                job.source.adapter_ref in {"builtin:sec_edgar@1", "builtin:thefly_public@1"}
                or job.source.source_id == "nrc_event_notifications"
            )
            and not message.metadata.get("media_enrichment", {}).get("succeeded")
        ):
            # Filing snippets, Fly previews and incomplete NRC events cannot replace full
            # economic content. Keep the failed result/receipt; a later observation can
            # retry through BodyResults without publishing incomplete news.
            await self.bus.storage.call(
                self.repository.complete_enrichment_job_with_outcome,
                job.job_id, job.claim_token, self._outcome_payload(job, message),
            )
            await self.bus.storage.call(body, job, message)
            return
        if job.owner_kind == "distribution_article":
            def finalize():
                with self.repository.atomic_intake() as db:
                    self.distribution.finalize_article(job, message, self._outcome_payload(job, message))
                    if job.work_kind=='recheck' and message.metadata.get('media_enrichment',{}).get('succeeded'):
                        from doxagent.message_bus_v2.schema import TickerSourceBinding
                        targets=db.execute("SELECT binding_json FROM distribution_deliveries WHERE article_id=? AND state IN ('PUBLISHED','DEDUPLICATED')",(job.article_id,)).fetchall()
                        for row in targets:
                            snapshot=TickerSourceBinding.model_validate_json(row[0])
                            binding=self.repository.get_binding(snapshot.binding_id)
                            if not binding or not binding.enabled:continue
                            known=self.repository.known_published_article(binding,message)
                            if known:self.bus._accept_message(source=job.source,binding=binding,message=message,
                                bootstrap=False,trusted_enrichment=True,enrichment_input=job.message,
                                known_article_raw_id=known.raw_message_id)
                    body(job, message)

            await self.bus.storage.call(finalize, _lane_priority=0 if job.work_kind not in {'recheck','capability_resume'} and not job.bootstrap else 1)
            return
        assert job.binding is not None

        def finalize_binding():
            with self.repository.atomic_intake():
                accepted = self.bus._accept_message(
                    source=job.source,
                    binding=job.binding,
                    message=message,
                    bootstrap=job.bootstrap,
                    collected_at=job.created_at,
                    trusted_enrichment=True,
                    enrichment_input=job.message,
                    enrichment_claim=(job.job_id, job.claim_token) if job.claim_token else None,
                    known_article_raw_id=job.known_article_raw_id,
                )
                self.repository.complete_enrichment_job_with_outcome(
                    job.job_id, job.claim_token, self._outcome_payload(job, message))
            return accepted

        try:
            accepted = await self.bus.storage.call(finalize_binding,
                _lane_priority=0 if job.work_kind not in {'recheck','capability_resume'} and not job.bootstrap else 1)
        except RuntimeError as exc:
            if not job.known_article_raw_id or str(exc) not in {
                "known_article_revision_identity_changed", "known_article_revision_not_authorized"
            }:
                raise
            await self.bus.storage.call(self.repository.reject_known_article_update,job,str(exc))
            logger.warning("article update rejected job_id=%s reason=%s",job.job_id,str(exc))
            return
        await self.bus.record_consumable(accepted, message)
        await self.bus.storage.call(body, job, message)

    @staticmethod
    def _outcome_payload(job: EnrichmentJob, message: RawMessageInput) -> dict[str, object] | None:
        enrichment = message.metadata.get("media_enrichment", {})
        trace = enrichment.get("site_access_trace") or []
        final_access = trace[-1] if isinstance(trace, list) and trace else {}
        return {
            "job_id": job.job_id,
            "execution_id": job.execution_id,
            "logical_job_id": job.job_id,
            "final_site_id": enrichment.get("site_id") or final_access.get("site_id") or "generic",
            "strategy_ref": enrichment.get("strategy_ref")
            or final_access.get("strategy_ref")
            or "builtin:generic@1",
            "combination_id": final_access.get("combination_id"),
            "outcome": enrichment.get("outcome") or "UNAVAILABLE",
            "reason": enrichment.get("reason_code"),
            "completed_at": utc_now().isoformat(),
            "payload": {
                "cache_reused": bool(enrichment.get("reused_from_execution_id")),
                "site_outcome": enrichment.get("pipeline_version") == "body_v2.2" and message.metadata.get("v2_body_completion",{}).get("network_attempted",True),
                "source_id": job.source.source_id,
                "ticker": job.binding.ticker if job.binding else None,
                "article_id": job.article_id,
                "url": message.url,
                "access_trace": trace,
            },
        }

    async def _flush_outcomes(self, *, force: bool = False) -> None:
        try:
            if self.live:
                await self.live.maintain()
                await self.live.claim(0)
            await self._deliver_outcomes(force=force)
        except (sqlite3.OperationalError, WriteAdmissionBusy) as exc:
            if not _storage_busy(exc):
                raise
            # Site deduplicates execution IDs. An ack failure leaves this durable
            # queue replayable; it must not cancel unrelated in-flight bodies.
            logger.warning('Site outcome acknowledgement deferred for storage contention')

    async def _deliver_outcomes(self, *, force: bool = False) -> None:
        if self.site_access_client is None:
            return
        now = time.monotonic()
        if not force and now - self._last_outbox_flush < 10:
            return
        self._last_outbox_flush = now
        rows = await self.bus.storage.read(self.repository.list_site_strategy_outbox, limit=100)
        if not rows:
            return
        ids = [str(row["outbox_id"]) for row in rows]
        try:
            outcomes = [BodyOutcome.model_validate(row["payload"]) for row in rows]
            await self.site_access_client.submit_outcomes(outcomes)
        except Exception:
            await self.bus.storage.call(self.repository.retry_site_strategy_outbox, ids)
            logger.warning("Site Strategy outcome flush failed", exc_info=True)
        else:
            await self.bus.storage.call(self.repository.confirm_site_strategy_outbox, ids)

    def _retry_after(self, attempts: Sequence[FetchAttempt]) -> float:
        values = [item.retry_after_seconds for item in attempts if item.retry_after_seconds]
        return max(values, default=float(self.retry_delay_seconds))

    @staticmethod
    def _retryable(result: MediaExtractionResult) -> bool:
        reason = (result.reason or "").lower()
        if reason in {
            "deadline_exceeded",
            "subscription_required",
            "login_required",
            "reauth_required",
            "entitlement_missing",
            "challenge_required",
            "non_article_target",
            "publisher_identity_mismatch",
        }:
            return False
        # Preserve the already deployed finite retry for budget deferrals.
        if reason in {"site_budget_deferred", "site_recovery_pending"}:
            return True
        status = result.http_status
        if status is None and result.attempts and result.attempts[-1].reason == result.reason:
            status = result.attempts[-1].status_code
        if status in {408, 425, 429} or (status is not None and status >= 500):
            return True
        return any(
            marker in reason
            for marker in (
                "timeout",
                "connect",
                "connection",
                "network",
                "resolve",
                "reset",
                "refused",
                "transport",
                "ssl",
                "temporarily",
                "rate_limit",
                "domain_cooldown",
                "google_url_resolution_failed",
            )
        )


__all__ = ["ContentEnrichmentHub"]
