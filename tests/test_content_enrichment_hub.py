from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from doxagent.content_enrichment.service import ContentEnrichmentHub
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import (
    ContentEnrichmentMode,
    PollResult,
    RawMessageInput,
    SourceDefinition,
    new_id,
    utc_now,
)
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.monitoring.media_enrichment import (
    DomainFetchController,
    FetchAttempt,
    FetchFailure,
    MediaEnrichmentRecord,
    MediaExtractionResult,
    _resolve_fetch_url,
)


def _setup(tmp_path: Path):
    repository = MessageBusV2Repository(tmp_path / "bus.sqlite3")
    bus = MessageBusV2Service(repository, enrichment_queue_enabled=True)
    bus.bootstrap()
    bus.start_ticker("MU")
    source = bus.require_source("finnhub_company_news")
    binding = repository.get_binding("MU:finnhub_company_news")
    assert binding is not None
    return repository, bus, source, binding


def _message(index: int, *, body: str | None = None, summary: str | None = None):
    return RawMessageInput(
        external_id=str(index),
        title=f"Title {index}",
        body=body,
        summary=summary,
        source="Reuters",
        publisher_name="Reuters",
        url=f"https://example.test/article/{index}",
        published_at=datetime.now(UTC),
        raw_payload={"id": index},
    )


def test_raw_input_allows_empty_body_and_summary() -> None:
    assert _message(59).fallback_body == ""


async def test_closed_poll_updates_health_but_preserves_realtime_cursor(tmp_path):
    from doxagent.message_bus_v2.admission import AdmissionContext

    repository, bus, source, binding = _setup(tmp_path)
    now = datetime.now(UTC)
    old = repository.get_poll_state(binding).model_copy(update={
        "checkpoint": {"live_cursor": "unchanged"},
        "bootstrap_complete": False,
        "next_dispatch_at": now + timedelta(seconds=60),
    })
    repository.save_poll_state(old)
    bus.record_poll_failure(binding, code="OLD_FAILURE", message="old", attempted_at=now - timedelta(days=1))
    await bus.accept_poll_result(source=source, binding=binding,
        result=PollResult(messages=[], next_checkpoint={"sweep_cursor": "separate"}),
        attempted_at=now,
        admission_context=AdmissionContext(mode="CLOSED_SWEEP", sweep_id="sweep", source_task_id="source", window_start=now - timedelta(days=1), cutoff=now),
    )
    current = repository.get_poll_state(binding)
    assert current.status.value == "succeeded" and current.last_error_code is None
    assert current.last_success_at == now
    assert current.checkpoint == old.checkpoint
    assert current.bootstrap_complete is False
    assert current.next_dispatch_at == old.next_dispatch_at


def test_closed_batch_queue_wait_does_not_spend_first_fetch_budget(tmp_path):
    from doxagent.content_enrichment.schema import EnrichmentJob, EnrichmentJobStatus
    from doxagent.message_bus_v2.admission import AdmissionContext

    repository, _, source, binding = _setup(tmp_path)
    now = datetime.now(UTC)
    created = now - timedelta(minutes=8)
    message = _message(600).model_copy(update={
        "published_at": created,
        "admission_context": AdmissionContext(mode="CLOSED_SWEEP", sweep_id="test-sweep", source_task_id="test-source", window_start=created - timedelta(hours=1), cutoff=created + timedelta(minutes=1)),
    })
    job = EnrichmentJob(job_id="closed-budget", intake_key="closed-budget", poll_run_id="test", source=source, binding=binding, message=message, created_at=created, not_before=created, deadline_at=created + timedelta(seconds=180))
    repository.enqueue_enrichment_job(job)
    claimed = repository.claim_enrichment_jobs(limit=1, now=now)[0]
    assert claimed.deadline_at == created + timedelta(seconds=180)
    assert claimed.created_at == created
    assert claimed.message.admission_context == message.admission_context
    repository.requeue_enrichment_job(claimed.model_copy(update={"status": EnrichmentJobStatus.RETRY_WAIT, "not_before": now}))
    retried = repository.claim_enrichment_jobs(limit=1, now=now + timedelta(seconds=60))[0]
    assert retried.deadline_at == claimed.deadline_at


def test_legacy_short_source_without_mode_defaults_to_blacklist() -> None:
    source = SourceDefinition.model_validate(
        {
            "source_id": "stocktwits_messages",
            "display_name": "Stocktwits",
            "kind": "api",
            "adapter_ref": "builtin:stocktwits_messages",
            "scheduler_group": "stocktwits_messages",
        }
    )
    assert source.content_enrichment_mode is ContentEnrichmentMode.SKIP


class _ConcurrentExtractor:
    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.calls = 0

    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        await asyncio.sleep(1)
        self.active -= 1
        return MediaExtractionResult(
            record=record,
            content=f"Full article for {record.title}",
            final_url=record.url,
            source_name="example.test",
        )


class _VolatileExtractor:
    def __init__(self) -> None:
        self.calls = 0

    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        self.calls += 1
        return MediaExtractionResult(
            record=record,
            content=f"Article body with live quote {self.calls}%",
            final_url=record.url,
            source_name="example.test",
        )


class _GovernedExtractor:
    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        return MediaExtractionResult(
            record=record,
            content="Governed full article body",
            final_url=record.url,
            source_name="example.test",
            attempts=(FetchAttempt("browser",record.url,status_code=200),),
            diagnostics={
                "site_id": "generic",
                "strategy_ref": "builtin:generic_body@1",
                "outcome": "FULL",
                "site_access_trace": [
                    {
                        "site_id": "generic",
                        "combination_id": "generic-direct",
                        "profile_id": "generic-direct-profile",
                        "egress_id": "direct",
                        "strategy_ref": "builtin:generic_body@1",
                    }
                ],
            },
        )


class _OutcomeClient:
    def __init__(self) -> None:
        self.outcomes = []
        self.fail_once = True

    async def submit_outcomes(self, outcomes) -> None:
        if self.fail_once:
            self.fail_once = False
            raise OSError("owner temporarily unavailable")
        self.outcomes.extend(outcomes)


async def test_body_v22_result_uses_transactional_outbox_and_confirms_delivery(
    tmp_path: Path,
) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    bus.enrichment_pipeline_version = "body_v2.2"
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(58, summary="provider summary"),
        bootstrap=False,
        poll_run_id=new_id("poll"),
    )
    client = _OutcomeClient()
    hub = ContentEnrichmentHub(
        repository,
        bus,
        extractor=_GovernedExtractor(),
        site_access_client=client,  # type: ignore[arg-type]
    )

    assert await hub.run_once() == 1
    with repository._connect() as connection:
        pending = connection.execute(
            "select status,payload_json from site_strategy_result_outbox"
        ).fetchall()
    assert len(pending) == 1
    assert pending[0]["status"] == "PENDING"
    assert '"final_site_id": "generic"' in pending[0]["payload_json"]
    assert repository.list_enrichment_jobs() == []

    # Move the deterministic retry window forward without sleeping.
    with repository.transaction() as connection:
        connection.execute(
            "update site_strategy_result_outbox set next_attempt_at=?",
            (datetime.now(UTC).isoformat(),),
        )
    assert await hub.run_once() == 0
    assert len(client.outcomes) == 1
    assert client.outcomes[0].outcome == "FULL"
    assert repository.list_site_strategy_outbox() == []
    with repository._connect() as connection:
        assert connection.execute('SELECT count(*) FROM site_strategy_result_outbox').fetchone()[0] == 0


async def test_outcome_ack_contention_keeps_queue_without_crashing_body_worker(tmp_path, monkeypatch):
    from doxagent.message_bus_v2.storage_lane import WriteAdmissionBusy
    repository, bus, source, binding = _setup(tmp_path)
    bus.enrichment_pipeline_version = 'body_v2.2'
    bus.enqueue_enrichment(source=source, binding=binding, message=_message(59),
        bootstrap=False, poll_run_id=new_id('poll'))
    client = _OutcomeClient()
    client.fail_once = False
    hub = ContentEnrichmentHub(repository, bus, extractor=_GovernedExtractor(), site_access_client=client)
    original = repository.confirm_site_strategy_outbox

    def busy(ids):
        raise WriteAdmissionBusy()

    monkeypatch.setattr(repository, 'confirm_site_strategy_outbox', busy)
    assert await hub.run_once() == 1
    assert len(repository.list_site_strategy_outbox()) == 1
    assert repository.list_enrichment_jobs() == []
    monkeypatch.setattr(repository, 'confirm_site_strategy_outbox', original)
    await hub._flush_outcomes(force=True)
    assert repository.list_site_strategy_outbox() == []


async def test_completed_bootstrap_payload_is_not_reenriched_or_published(
    tmp_path: Path,
) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    extractor = _VolatileExtractor()
    hub = ContentEnrichmentHub(repository, bus, extractor=extractor)

    first = await bus.accept_poll_result(
        source=source,
        binding=binding,
        result=PollResult(messages=[_message(60, summary="provider summary")]),
    )
    assert first.queued_count == 1
    assert await hub.run_once() == 1
    assert repository.latest_stream_offset("MU") == 0

    repeated = await bus.accept_poll_result(
        source=source,
        binding=binding,
        result=PollResult(messages=[_message(60, summary="provider summary")]),
    )

    assert repeated.queued_count == 0
    assert repository.list_enrichment_jobs() == []
    assert len(repository.list_raw(ticker="MU")) == 1
    assert repository.latest_stream_offset("MU") == 0
    assert extractor.calls == 1


async def test_active_queue_keeps_distinct_provider_revisions(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    original = _message(61, summary="provider summary").model_copy(
        update={"raw_payload": {"id": 61, "headline": "original"}}
    )
    corrected = original.model_copy(
        update={
            "title": "Corrected title",
            "raw_payload": {"id": 61, "headline": "corrected"},
        }
    )

    _, first_created = bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=original,
        bootstrap=False,
        poll_run_id="poll-original",
    )
    _, second_created = bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=corrected,
        bootstrap=False,
        poll_run_id="poll-corrected",
    )

    assert first_created is True
    assert second_created is True
    assert len(repository.list_enrichment_jobs()) == 2


async def test_worker_surfaces_finalization_infrastructure_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(62, summary="provider summary"),
        bootstrap=False,
        poll_run_id="poll-failure",
    )

    def fail_finalization(**_kwargs):
        raise RuntimeError("sqlite unavailable")

    monkeypatch.setattr(bus, "_accept_message", fail_finalization)
    hub = ContentEnrichmentHub(repository, bus, extractor=_ConcurrentExtractor())

    with pytest.raises(RuntimeError, match="sqlite unavailable"):
        await hub.run_once()


async def test_empty_content_stays_raw_only(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    source = source.model_copy(update={"content_enrichment_mode": ContentEnrichmentMode.SKIP})
    empty = _message(63).model_copy(update={"title": None, "body": None, "summary": None})
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=empty,
        bootstrap=False,
        poll_run_id="poll-empty",
    )
    hub = ContentEnrichmentHub(repository, bus, extractor=_ForbiddenExtractor())

    assert await hub.run_once() == 1
    raw = repository.list_raw(ticker="MU")[0]
    assert raw.processing_status.value == "completed"
    assert raw.metadata["content_unavailable"]["reason"] == "missing_title_and_body"
    assert repository.list_standard(ticker="MU") == []
    assert repository.latest_stream_offset("MU") == 0


async def test_global_queue_limits_concurrency_and_keeps_overflow(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    poll = await bus.accept_poll_result(
        source=source,
        binding=binding,
        result=PollResult(
            messages=[_message(index, summary="provider summary") for index in range(10)]
        ),
    )
    assert poll.queued_count == 10
    assert repository.list_raw(ticker="MU") == []
    extractor = _ConcurrentExtractor()
    hub = ContentEnrichmentHub(repository, bus, extractor=extractor, concurrency=8)

    assert await hub.run_once() == 8
    assert len(repository.list_enrichment_jobs()) == 2
    assert extractor.max_active == 8
    assert await hub.run_once() == 2
    assert repository.list_enrichment_jobs() == []
    assert len(repository.list_raw(ticker="MU")) == 10


class _RetryExtractor:
    def __init__(self) -> None:
        self.calls = 0

    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        self.calls += 1
        if self.calls == 1:
            attempt = FetchAttempt(
                phase="direct",
                url=record.url or "",
                status_code=429,
                reason="http_429",
                transient_hint=True,
            )
            return MediaExtractionResult(
                record=record,
                reason="http_429",
                http_status=429,
                attempts=(attempt,),
            )
        return MediaExtractionResult(
            record=record,
            content="Recovered full article body",
            final_url="https://publisher.test/final",
            source_name="publisher.test",
        )


async def test_retry_once_then_identity_and_raw_use_enriched_body(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(1, summary="provider summary"),
        bootstrap=False,
        poll_run_id=new_id("poll"),
    )
    extractor = _RetryExtractor()
    hub = ContentEnrichmentHub(
        repository, bus, extractor=extractor, concurrency=8, retry_delay_seconds=0
    )

    assert await hub.run_once() == 1
    assert len(repository.list_enrichment_jobs()) == 1
    assert repository.list_raw(ticker="MU") == []
    assert await hub.run_once() == 1

    raw = repository.list_raw(ticker="MU")[0]
    assert raw.body == "Recovered full article body"
    assert raw.publisher_name == "Reuters"
    assert raw.resolved_domain == "publisher.test"
    assert raw.metadata["media_enrichment"]["attempts"][0]["status_code"] == 429
    assert extractor.calls == 2


async def test_storage_deferral_preserves_content_retry_budget_and_deadline(tmp_path):
    repository, bus, source, binding = _setup(tmp_path)
    bus.enqueue_enrichment(source=source, binding=binding,
        message=_message(901, summary="provider summary"), bootstrap=False,
        poll_run_id=new_id("poll"))

    class Extractor:
        async def extract(self, record):
            return MediaExtractionResult(record=record, reason="storage_unavailable")

    hub = ContentEnrichmentHub(repository, bus, extractor=Extractor())
    initial = repository.list_enrichment_jobs()[0]
    assert await hub.run_once() == 1
    queued = repository.list_enrichment_jobs()[0]
    assert queued.attempt_count == 0
    assert queued.budget_started_at is not None
    assert queued.deadline_at == initial.first_task_at + timedelta(seconds=180)
    assert queued.created_at == initial.created_at
    assert queued.not_before > initial.not_before
    assert repository.list_raw(ticker="MU") == []


class _RedirectRateLimitedSession:
    async def get(self, *_args, **_kwargs):
        class Response:
            status_code = 429
            headers = {"Retry-After": "1"}
            text = "rate limited"
            url = "https://finnhub.io/api/news?id=1"

        return Response()


async def test_finnhub_redirect_429_is_structured_and_retryable() -> None:
    controller = DomainFetchController()
    with pytest.raises(FetchFailure) as captured:
        await _resolve_fetch_url(
            _RedirectRateLimitedSession(),  # type: ignore[arg-type]
            "https://finnhub.io/api/news?id=1",
            controller,
        )
    attempt = captured.value.attempt
    assert attempt.status_code == 429
    assert attempt.transient_hint is True
    assert attempt.retry_after_seconds == 1
    record = MediaEnrichmentRecord(
        standard_message_id="standard",
        raw_message_id="raw",
        source_id="finnhub_company_news",
        ticker="MU",
        title="Title",
        body="summary",
        url="https://finnhub.io/api/news?id=1",
        raw_url="https://finnhub.io/api/news?id=1",
        source_name="Finnhub",
    )
    assert ContentEnrichmentHub._retryable(
        MediaExtractionResult(record=record, reason="http_429", attempts=(attempt,))
    )


class _ForbiddenExtractor:
    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        raise AssertionError("blacklisted short-message sources must not make network calls")


async def test_blacklist_skips_network_and_body_falls_back_to_summary(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    source = source.model_copy(update={"content_enrichment_mode": ContentEnrichmentMode.SKIP})
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(2, summary="summary survives"),
        bootstrap=False,
        poll_run_id=new_id("poll"),
    )
    hub = ContentEnrichmentHub(repository, bus, extractor=_ForbiddenExtractor())

    assert await hub.run_once() == 1
    raw = repository.list_raw(ticker="MU")[0]
    assert raw.body == "summary survives"
    assert raw.metadata["media_enrichment"]["reason"] == "source_blacklist"


class _PermanentFailureExtractor:
    async def extract(self, record: MediaEnrichmentRecord) -> MediaExtractionResult:
        return MediaExtractionResult(
            record=record,
            reason="http_404",
            http_status=404,
            final_url=record.url,
        )


async def test_permanent_failure_keeps_native_body_without_retry(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(3, body="native body", summary="lower priority summary"),
        bootstrap=False,
        poll_run_id=new_id("poll"),
    )
    hub = ContentEnrichmentHub(repository, bus, extractor=_PermanentFailureExtractor())

    assert await hub.run_once() == 1
    assert repository.list_enrichment_jobs() == []
    raw = repository.list_raw(ticker="MU")[0]
    assert raw.body == "native body"
    assert raw.metadata["v2_body_completion"]["attempt_count"] == 1


async def test_late_queue_preserves_original_admission_and_gets_real_fetch_budget(tmp_path: Path) -> None:
    repository, bus, source, binding = _setup(tmp_path)
    bus.enqueue_enrichment(
        source=source,
        binding=binding,
        message=_message(4, summary="deadline fallback"),
        bootstrap=False,
        poll_run_id=new_id("poll"),
        collected_at=datetime.now(UTC) - timedelta(minutes=11),
    )
    extractor = _RetryExtractor()
    hub = ContentEnrichmentHub(repository, bus, extractor=extractor, retry_delay_seconds=0)

    assert await hub.run_once() == 1
    assert extractor.calls == 1
    assert await hub.run_once() == 1
    assert repository.list_enrichment_jobs() == []
    assert repository.list_raw(ticker="MU")[0].body == "Recovered full article body"
    assert extractor.calls == 2


async def test_independent_recheck_updates_original_without_republication(tmp_path):
    from doxagent.content_enrichment.rechecks import enqueue_due
    from doxagent.message_bus_v2.body_results import ArticleBodyResults
    repo,bus,source,binding=_setup(tmp_path)
    repo.body_recheck_enabled = True
    bus.enqueue_enrichment(source=source,binding=binding,message=_message(910),bootstrap=False,poll_run_id='first')
    class Extractor:
        calls=0
        async def extract(self,record):
            self.calls+=1
            return MediaExtractionResult(record=record,content=('Initial complete article with investment details.' if self.calls==1 else 'Updated complete article: investment doubles to one billion dollars.'),
                final_url=record.url,diagnostics={'outcome':'FULL'})
    extractor=Extractor();hub=ContentEnrichmentHub(repo,bus,extractor=extractor)
    await hub.run_once()
    offset=repo.latest_stream_offset('MU');raw=repo.list_raw(ticker='MU')[0]
    results=ArticleBodyResults(repo)
    key=repo.list_enrichment_jobs(include_terminal=True)[0].body_result_key
    value=results.get(key);value['next_check_at']=(utc_now()-timedelta(seconds=1)).isoformat()
    with repo.transaction() as db:results._save(db,value)
    assert enqueue_due(repo)==0
    await hub.run_once()
    assert extractor.calls==1
    assert repo.latest_stream_offset('MU')==offset
    assert repo.get_raw(raw.raw_message_id).body.startswith('Initial complete article')


@pytest.mark.parametrize('delay',[None,0,75])
async def test_capability_wait_resumes_browser_without_repeating_http(tmp_path,delay):
    from doxagent.content_enrichment.transport import RESUME_STAGE
    repo,bus,source,binding=_setup(tmp_path)
    bus.enqueue_enrichment(source=source,binding=binding,message=_message(920),bootstrap=False,poll_run_id='recovery')
    stages=[]
    class Extractor:
        async def extract(self,record):
            stages.append(RESUME_STAGE.get())
            if len(stages)==1:
                return MediaExtractionResult(record=record,reason='site_recovery_pending',attempts=(
                    FetchAttempt(phase='browser',url=record.url,reason='site_recovery_pending',retry_after_seconds=delay),))
            return MediaExtractionResult(record=record,content='Recovered full news article.',diagnostics={'outcome':'FULL'})
    hub=ContentEnrichmentHub(repo,bus,extractor=Extractor())
    before=utc_now();await hub.run_once()
    if delay and delay >= 15:
        assert not repo.list_enrichment_jobs()
        assert stages == [None]
        return
    job=repo.list_enrichment_jobs()[0]
    assert (job.not_before-before).total_seconds()>=(5 if delay is None else delay)-1
    await hub.run_once(now=job.not_before+timedelta(seconds=1))
    assert stages==[None,'browser']


def test_pending_durable_input_skips_rebuilding_body_job_without_claiming_success(tmp_path, monkeypatch):
    repo, bus, source, binding = _setup(tmp_path)
    message = _message(61001)
    job, created = bus.enqueue_enrichment(source=source,binding=binding,message=message,bootstrap=False,poll_run_id='receipt-test')
    assert created and job is not None
    from doxagent.message_bus_v2.body_results import ArticleBodyResults
    advanced,_=ArticleBodyResults(repo).schedule(
        message.model_copy(update={'summary':'Another provider supplies a different teaser.',
                                   'metadata': {'language': 'en'}}),
        'another-provider',now=utc_now(),
    )
    assert advanced['check_seq'] > 1
    monkeypatch.setattr(repo,'known_published_article',lambda *a,**k: (_ for _ in ()).throw(AssertionError('heavy body lookup')))
    assert bus.enqueue_enrichment(source=source,binding=binding,message=message,bootstrap=False,poll_run_id='receipt-test') == (None,False)
    assert len(repo.list_enrichment_jobs()) == 1
    assert repo.latest_stream_offset(binding.ticker) == 0
    policy=f'{bus.enrichment_pipeline_version}:{source.version}:{binding.version}'
    changed=message.model_copy(update={'summary':'Materially changed investment details'})
    assert not repo.reuse_unchanged_observation(changed,binding,policy,utc_now())
    other_language=message.model_copy(update={'metadata':{'language':'ko'}})
    assert not repo.reuse_unchanged_observation(other_language,binding,policy,utc_now())
    assert not repo.reuse_unchanged_observation(message,binding,'new-policy',utc_now())


def test_failed_input_receipt_only_skips_inside_existing_retry_window(tmp_path):
    from types import SimpleNamespace

    from doxagent.content_enrichment.schema import EnrichmentJobStatus
    from doxagent.message_bus_v2.admission import AdmissionContext
    from doxagent.message_bus_v2.body_results import ArticleBodyResults

    repo,bus,source,binding=_setup(tmp_path)
    message=_message(61002); now=utc_now()
    job,_=bus.enqueue_enrichment(source=source,binding=binding,message=message,bootstrap=False,poll_run_id='receipt-test')
    results=ArticleBodyResults(repo)
    assert results.acquire(job.body_result_key,'failure',now=now)
    results.finish(job.body_result_key,'failure',job.message,SimpleNamespace(succeeded=False,reason='no_authenticated_profile_available',diagnostics={}),now=now)
    repo.requeue_enrichment_job(job.model_copy(update={'status':EnrichmentJobStatus.FAILED}))
    policy=f'{bus.enrichment_pipeline_version}:{source.version}:{binding.version}'
    assert repo.reuse_unchanged_observation(message,binding,policy,now+timedelta(seconds=1))
    assert repo.reuse_unchanged_observation(message,binding,policy,now+timedelta(hours=1))
    sweep=message.model_copy(update={'admission_context':AdmissionContext(mode='CLOSED_SWEEP',sweep_id='s',source_task_id='t',window_start=now-timedelta(days=1),cutoff=now)})
    assert not repo.reuse_unchanged_observation(sweep,binding,policy,now+timedelta(seconds=1))
    assert repo.latest_stream_offset(binding.ticker) == 0


def test_foreground_body_claim_skips_recheck_backlog_through_partial_index(tmp_path,monkeypatch):
    from doxagent.content_enrichment.schema import EnrichmentJobStatus

    repo,bus,source,binding=_setup(tmp_path)
    repo.body_recheck_enabled = True
    now=utc_now()
    job,_=bus.enqueue_enrichment(source=source,binding=binding,message=_message(61003),bootstrap=False,poll_run_id='claim-index')
    recheck=job.model_copy(update={'work_kind':'recheck','status':EnrichmentJobStatus.QUEUED})
    repo.requeue_enrichment_job(recheck)
    with repo._connect() as db:
        plan=' '.join(str(r[3]) for r in db.execute("EXPLAIN QUERY PLAN SELECT data_json FROM content_enrichment_jobs WHERE status IN ('queued','retry_wait') AND not_before<=? AND coalesce(json_extract(data_json,'$.work_kind'),'new_article')!='recheck' ORDER BY created_at LIMIT 1024",(now.isoformat(),)))
        assert 'idx_mbv2_enrichment_foreground_ready' in plan
    original=repo.transaction
    monkeypatch.setattr(repo,'transaction',lambda: (_ for _ in ()).throw(AssertionError('empty claim reserves writer')))
    assert repo.claim_enrichment_jobs(limit=8,now=now+timedelta(seconds=1),allow_rechecks=False)==[]
    monkeypatch.setattr(repo,'transaction',original)
    claimed=repo.claim_enrichment_jobs(limit=8,now=now+timedelta(seconds=1),allow_rechecks=True)
    assert claimed == []  # No compatibility switch can re-enable historical rechecks.
