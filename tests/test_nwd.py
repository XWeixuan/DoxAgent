"""Strategy isolation, freshness, concurrent recovery and the real Bus publication path."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.schema import RawMessageInput, utc_now
from doxagent.nwd.bus import reconcile
from doxagent.nwd.entities import Securities
from doxagent.nwd.freshness import BROADTAPE, early_expired, publication
from doxagent.nwd.models import Models
from doxagent.nwd.repository import NwdRepository
from doxagent.nwd.rules import screen
from doxagent.nwd.schema import Publication, W4NResult
from doxagent.nwd.service import NwdService
from doxagent.persistent_runtime_v2.journal import RuntimeJournal


def test_strategy_startup_does_not_write_shared_schema():
    class Journal:
        def transaction(self, **kwargs):
            raise AssertionError("strategy startup must not scan/lock the shared database")

    assert NwdRepository(Journal()).journal is not None


@pytest.mark.parametrize(
    "test_mode,age,accepted",
    [(False, 60, True), (False, 61, False), (True, 89, True), (True, 90, True), (True, 91, False)],
)
def test_test_mode_freshness_boundary(test_mode, age, accepted):
    from doxagent.nwd.schema import NwdConfig

    now = utc_now()
    p = Publication(
        lower=now - timedelta(seconds=age),
        upper=now - timedelta(seconds=age - 1),
        precision="second",
        evidence="test",
    )
    assert (p.admission(now, NwdConfig(test_mode=test_mode).freshness_seconds) is None) == accepted


async def test_mode_is_frozen_and_change_fences_pending_cases(tmp_path):
    r = repository(tmp_path)
    cfg = r.configure({"test_mode": True}, 1)
    c = accept(r, "test-mode")
    assert c["freshness_seconds"] == 90 and c["test_mode"] is True
    s = NwdService(r, None, None)
    s.clock = lambda: datetime.fromisoformat(c["publication"]["lower"]) + timedelta(seconds=75)
    assert await s.fresh(c)
    formal = r.configure({"test_mode": False}, cfg.revision)
    assert formal.epoch == cfg.epoch + 1
    assert r.transition(c["case_id"], "W3_PENDING") == "CANCELLED"
    assert r.detail(c["case_id"])["freshness_seconds"] == 90


@pytest.mark.parametrize("test_mode,seconds", [(False, 60), (True, 90)])
@pytest.mark.parametrize("minute", [False, True])
async def test_w3_worker_deadline_uses_case_mode(tmp_path, test_mode, seconds, minute):
    captured = []

    class Worker:
        async def prepare_thread(self, request):
            return {"thread_id": "child"}

        async def run(self, request):
            captured.append(request)
            return SimpleNamespace(
                status="succeeded",
                final_response='{"decision":"NO_TRADE",'
                '"reason":"test","prior_expectation":null,"expectation_delta":null}',
                job_id="job",
                thread_id="child",
                telemetry=None,
            )

    r = repository(tmp_path)
    r.configure({"test_mode": test_mode}, 1)
    c = accept(r)
    c["target_ticker"] = "MU"
    anchor = datetime.fromisoformat(c["publication"]["lower"])
    if minute:
        m = broadtape()
        anchor = m.published_at
        c["publication"] = publication(
            m, BROADTAPE, first_seen_at=anchor + timedelta(seconds=36)
        ).model_dump(mode="json")
    m = Models(Worker(), None, None, "prompts/persistent_runtime_v2")

    async def warm(tier):
        return "parent"

    async def allowed():
        return True

    m.warm = warm
    await m.w3(c, allowed)
    assert captured[0].dispatch_not_after == anchor + timedelta(seconds=seconds)
    m.close()


def message(age=0, **updates):
    return RawMessageInput(
        title="Micron announces new supply agreement",
        body="Micron Technology announces a material new supply agreement. " * 15,
        url="https://www.businesswire.com/news/home/20261222001/en/Micron",
        source="Business Wire",
        published_at=utc_now() - timedelta(seconds=age),
        publication_time_basis="EXACT",
        raw_payload={},
        metadata={"publication_time_precision": "second", "content_evidence": {"kind": "FULL"}},
        **updates,
    )


def securities():
    return Securities(
        dict(
            version="test",
            securities=[
                dict(symbol="MU", name="Micron Technology", names=["Micron Technology", "Micron"])
            ],
        )
    )


def repository(tmp_path):
    r = NwdRepository(RuntimeJournal(tmp_path / "runtime.sqlite3"))
    r.configure({"enabled": True}, 0)
    return r


def accept(r, key="stream-1", age=0):
    m = message(age)
    p = publication(m, "businesswire_massive").model_dump(mode="json")
    identity = r.accept(
        m, "businesswire_massive", [{"ticker": "MU", "name": "Micron"}], p, key, r.config().epoch
    )
    return r.detail(identity)


@pytest.mark.parametrize(
    "age,precision,expected",
    [
        (59, "second", None),
        (60, "minute", None),
        (61, "minute", "EXPIRED"),
        (119, "minute", "EXPIRED"),
        (120, "minute", "EXPIRED"),
        (61, "second", "EXPIRED"),
        (121, "minute", "EXPIRED"),
        (-5, "second", "FUTURE_PUBLICATION"),
    ],
)
def test_clock_preserves_precision(age, precision, expected):
    now = datetime.now(UTC)
    lower = now - timedelta(seconds=age)
    p = Publication(
        lower=lower,
        upper=lower + timedelta(seconds=60 if precision == "minute" else 1),
        precision=precision,
        evidence="test",
    )
    assert p.admission(now) == expected


def broadtape():
    return message().model_copy(
        update={
            "published_at": utc_now().replace(second=0, microsecond=0),
            "metadata": {"provider": "ibkr", "transport": "tick_292"},
        }
    )


@pytest.mark.parametrize("seconds", [60, 90])
def test_provider_minute_is_bounded_by_article_and_capture(seconds):
    from doxagent.message_bus_v2.admission import AdmissionContext

    m = broadtape()
    seen = m.published_at + timedelta(seconds=24)
    m.admission_context = AdmissionContext(observed_at=seen)
    p = publication(m, BROADTAPE, first_seen_at=(seen + timedelta(seconds=4)).isoformat())
    assert p.evidence == "provider_clock" and p.precision == "minute"
    assert p.lower == m.published_at and p.first_seen_at == seen
    end = m.published_at + timedelta(seconds=seconds)
    assert p.admission(end, seconds) is None
    assert not early_expired(m, BROADTAPE, end, seconds)
    late = end + timedelta(microseconds=1)
    assert p.admission(late, seconds) == "EXPIRED"
    assert early_expired(m, BROADTAPE, late, seconds)
    old = seen - timedelta(minutes=5)
    assert publication(m, BROADTAPE, first_seen_at=old).admission(seen, seconds) == "EXPIRED"


def test_earliest_clock_wins_and_repost_does_not_reset_freshness():
    m = broadtape()
    t = m.published_at
    for offset, expected in [
        (-150, "publisher_page"),
        (35, "publisher_page"),
        (120, "provider_clock"),
    ]:
        m.metadata["media_enrichment"] = {
            "publisher_published_at": (t + timedelta(seconds=offset)).isoformat(),
            "publisher_time_precision": "second",
        }
        p = publication(m, BROADTAPE)
        assert p.evidence == expected
        assert p.admission(t + timedelta(seconds=40)) == ("EXPIRED" if offset < 0 else None)
        assert p.admission(t + timedelta(seconds=120)) == "EXPIRED"
    # A coarse page clock must not relax an earlier exact timestamp.
    m.metadata["media_enrichment"] = {"publisher_published_at": t.isoformat()}
    m.published_at = t + timedelta(seconds=7)
    assert publication(m, BROADTAPE).deadline(60) == t + timedelta(seconds=60)


def test_broadtape_assembly_does_not_restart_clock():
    m = broadtape()
    start = m.published_at
    callback = start + timedelta(seconds=12)
    assembled = start + timedelta(seconds=85)
    m.metadata["acquisition_received_at"] = callback.isoformat()
    assert early_expired(m, BROADTAPE, assembled, 60)
    assert not early_expired(m, BROADTAPE, assembled, 90)
    m.metadata["wire_material"] = {
        "members": [{"observed_at": assembled.isoformat()}, {"observed_at": start.isoformat()}]
    }
    p = publication(m, BROADTAPE, first_seen_at=assembled)
    assert p.first_seen_at == start
    assert p.admission(assembled, 60) == "EXPIRED"
    assert p.admission(assembled, 90) is None


def test_unknown_first_seen_is_not_a_provider_or_publisher_clock():
    missing = broadtape().model_copy(update={"publication_time_basis": "UNKNOWN_FIRST_SEEN"})
    assert publication(missing, BROADTAPE, first_seen_at=utc_now()) is None
    assert publication(broadtape(), "synoptic_prnewswire").evidence == "provider_clock"
    synoptic = message().model_copy(update={"metadata": {"provider": "synoptic"}})
    assert publication(synoptic, "synoptic_prnewswire").evidence == "publisher_feed"
    assert publication(synoptic, BROADTAPE).evidence == "publisher_feed"
    assert (
        publication(
            message().model_copy(update={"publication_time_basis": "UNKNOWN_FIRST_SEEN"}),
            "synoptic_prnewswire",
        )
        is None
    )
    m = message().model_copy(
        update={
            "metadata": {"media_enrichment": {"publisher_published_at": "2026-12-22T08:30:00Z"}},
            "publication_time_basis": "UNKNOWN_FIRST_SEEN",
        }
    )
    assert publication(m, "synoptic_prnewswire").precision == "minute"


def test_disclosure_rules_are_broad_and_solicitation_is_narrow():
    s = securities()
    assert screen(message(), s)[0][0]["ticker"] == "MU"
    assert (
        screen(
            message().model_copy(update={"title": "Shareholder alert: MU lead plaintiff deadline"}),
            s,
        )[1]
        == "NEGATIVE_SOLICITATION"
    )
    assert (
        screen(message().model_copy(update={"title": "Micron files lawsuit against supplier"}), s)[
            1
        ]
        is None
    )
    assert (
        screen(message().model_copy(update={"body": "Nothing here", "title": "No issuer"}), s)[1]
        == "NO_SECURITY"
    )
    assert s.identify("NYSE:MU and $MU")


def test_w4n_contract_and_original_prompt():
    with pytest.raises(ValueError):
        W4NResult(decision="DROP", target_ticker="MU", reason="x")
    m = Models(None, None, None, "prompts/persistent_runtime_v2")
    assert m.w4_prompt.startswith(
        open("prompts/persistent_runtime_v2/w4_r1.md", encoding="utf-8").read()
    )
    case = dict(
        case_id="nwd:1",
        service_tier="default",
        created_at="2026-12-22T10:00:00Z",
        target_ticker="MU",
    )
    req = m.request(case)
    assert req == m.request(case)
    assert req.web_search_mode == "live" and not req.research_assets_mcp_enabled
    assert req.model == "gpt-6.2-sol" and req.effort == "high" and req.w3_service_tier == "default"


def test_case_identity_intent_atomicity_epoch_and_native_content(tmp_path):
    r = repository(tmp_path)
    m = message().model_copy(update={"body": "long frozen evidence " * 10000})
    args = (
        m,
        "businesswire_massive",
        [{"ticker": "MU"}],
        publication(m, "businesswire_massive").model_dump(mode="json"),
        "stream",
        1,
    )
    identity = r.accept(*args)
    assert r.accept(*args) == identity
    assert len(r.list_cases()) == 1
    r.transition(identity, "W3_RUNNING", target_ticker="MU")
    r.transition(identity, "INTENT_RECORDED", w3_result={"decision": "LONG", "reason": "test"})
    r.transition(identity, "FAILED")
    assert r.detail(identity)["status"] == "INTENT_RECORDED"
    assert r.detail(identity)["message"]["body"] == m.body
    assert r.journal.get("nwd_intents", identity)["mode"] == "INTENTS_ONLY"
    with r.journal.transaction(write=False, expand=False) as db:
        raw = db.execute(
            "SELECT payload FROM runtime_values WHERE namespace='nwd_cases'"
        ).fetchone()[0]
        assert "$doxagent_content_v1" in raw and len(raw) < 10000
        assert db.execute("SELECT count(*) FROM runtime_tasks").fetchone()[0] == 0
    second = accept(r, "update")
    r.configure({"enabled": False}, 1)
    assert r.transition(second["case_id"], "W3_RUNNING") == "CANCELLED"
    assert r.accept(*args) is None


class FakeModels:
    def __init__(self):
        self.gate = asyncio.Event()
        self.started = []
        self.worker = self
        self.responses = SimpleNamespace()
        self.acks = []

    async def w4n(self, case):
        self.started.append(case["case_id"])
        await self.gate.wait()
        return {"decision": "PASS", "target_ticker": "MU", "reason": "test"}, {}

    async def w3(self, case, dispatch):
        if not await dispatch():
            return None, None
        return {
            "decision": "LONG",
            "reason": "test",
            "prior_expectation": "old",
            "expectation_delta": "new",
        }, {"job_id": case["case_id"]}

    async def acknowledge_job(self, job_id, **kwargs):
        self.acks.append(job_id)


async def test_concurrent_cases_and_second_freshness_gate(tmp_path):
    r, m = repository(tmp_path), FakeModels()
    cases = [accept(r, str(i)) for i in range(4)]
    s = NwdService(r, None, m)
    tasks = [asyncio.create_task(s.process(c)) for c in cases]
    for _ in range(100):
        if len(m.started) == 4:
            break
        await asyncio.sleep(0.01)
    assert len(m.started) == 4  # no global one-active-Case limit
    s.clock = lambda: utc_now() + timedelta(seconds=70)
    m.gate.set()
    await asyncio.gather(*tasks)
    assert all(r.detail(c["case_id"])["status"] == "EXPIRED" for c in cases)
    assert not m.acks


async def test_success_resume_does_not_duplicate_intent(tmp_path):
    r, m = repository(tmp_path), FakeModels()
    m.gate.set()
    s = NwdService(r, None, m)
    c = accept(r)
    await s.process(c)
    assert r.detail(c["case_id"])["status"] == "INTENT_RECORDED"
    assert r.pending() == []
    assert r.journal.get("nwd_intents", c["case_id"])["target_ticker"] == "MU"


async def test_w4n_dispatch_expiry_and_shared_io_isolation(tmp_path):
    import threading

    started, release = threading.Event(), threading.Event()

    class Responses:
        def complete(self, request):
            started.set()
            release.wait(2)
            raise ValueError("end isolated wait")

        def close(self):
            pass

    m = Models(None, Responses(), None, "prompts/persistent_runtime_v2")
    c = accept(repository(tmp_path))
    task = asyncio.create_task(m.w4n(c))
    assert await asyncio.to_thread(started.wait, 1)
    # The shared loop's default IO executor remains available during W4N network waits.
    assert await asyncio.wait_for(asyncio.to_thread(lambda: "ordinary"), 0.5) == "ordinary"
    release.set()
    with pytest.raises(ValueError, match="end isolated wait"):
        await task
    c["publication"]["lower"] = (utc_now() - timedelta(seconds=70)).isoformat()
    c["publication"]["upper"] = (utc_now() - timedelta(seconds=69)).isoformat()
    started.clear()
    with pytest.raises(TimeoutError, match="NWD_INPUT_EXPIRED_BEFORE_W4N"):
        await m.w4n(c)
    assert not started.is_set()
    m.close()


async def test_nwd_intent_cannot_enter_execution(tmp_path):
    from doxagent.trade_execution.intake import ExecutionIntake

    intake = ExecutionIntake(RuntimeJournal(tmp_path / "runtime.sqlite3"))
    with pytest.raises(ValueError, match="NWD_INTENTS_ONLY"):
        await intake.submit({"strategy_id": "NWD", "case_id": "nwd:test", "ticker": "MU"})


async def test_paused_recovery_releases_only_its_completed_worker_job(tmp_path, monkeypatch):
    from doxagent.nwd import bus as nwd_bus

    r, m = repository(tmp_path), FakeModels()
    case = accept(r)
    r.transition(case["case_id"], "W3_RUNNING", worker_job_id="owned-nwd-job")
    r.configure({"enabled": False}, 1)
    status = "running"

    async def lookup(identity):
        assert identity == "owned-nwd-job"
        return SimpleNamespace(status=status)

    m.lookup_job_id = lookup
    monkeypatch.setattr(nwd_bus, "reconcile", lambda *args: None)
    s = NwdService(r, SimpleNamespace(repository=None), m)
    await s.tick()
    assert r.detail(case["case_id"])["status"] == "CANCELLED"
    assert not m.acks and not m.started
    status = "succeeded"
    s._ack_retry.clear()
    await s.tick()
    assert m.acks == ["owned-nwd-job"] and r.pending() == []


async def test_lost_ack_recovers_without_another_assessment(tmp_path):
    r, m = repository(tmp_path), FakeModels()
    m.gate.set()
    case = accept(r)
    first = True

    async def ack(identity, **kwargs):
        nonlocal first
        if first:
            first = False
            raise ConnectionError("network unavailable")
        m.acks.append(identity)

    m.acknowledge_job = ack
    s = NwdService(r, None, m)
    await s.process(case)
    stored = r.detail(case["case_id"])
    assert stored["status"] == "INTENT_RECORDED" and stored["ack_pending"]
    await s.process(stored)
    assert len(m.started) == 1 and len(m.acks) == 1 and r.pending() == []


async def test_ordinary_publication_finishes_before_nwd_shared_body_work(tmp_path, monkeypatch):
    from dataclasses import replace

    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from doxagent.message_bus_v2.schema import UpdateActor
    from doxagent.nwd import bus as nwd_bus
    from tests.test_content_enrichment_hub import _GovernedExtractor, _setup
    from tests.test_massive_distribution import terms

    repo, bus, _, _ = _setup(tmp_path)
    revision = terms(repo)
    source = bus.require_source("businesswire_massive").model_copy(
        update={"delivery_mode": "production"}
    )
    repo.save_source(source)
    binding = bus.configure_binding(
        ticker="MU", source_id=source.source_id, actor=UpdateActor.SYSTEM
    )
    r = repository(tmp_path)
    reconcile(r, repo, r.config())
    repo._nwd_securities = securities()
    bus.live_queue = LiveQueue(bus)

    class Extractor(_GovernedExtractor):
        calls = 0

        async def extract(self, record):
            self.calls += 1
            return replace(await super().extract(record), content=message().body)

    extractor = Extractor()
    hub = ContentEnrichmentHub(repo, bus, extractor=extractor)
    live = bus.live_queue.repository
    rows = live.prepare_input(
        source,
        [(binding.binding_id, "MU", revision), ("NWD:" + source.source_id, "NWD", 0)],
        [message()],
        observed_at=utc_now().isoformat(),
        unit="HEAD",
    )
    live.accept(rows)
    await hub.run_once()
    entered, gate = asyncio.Event(), asyncio.Event()
    original = nwd_bus.process

    async def delayed(*args):
        entered.set()
        await gate.wait()
        return await original(*args)

    monkeypatch.setattr(nwd_bus, "process", delayed)
    worker = LiveDeliveryWorker(bus)
    task = asyncio.create_task(worker.run_available())
    await asyncio.wait_for(entered.wait(), 5)
    assert len(repo.read_stream("MU")) == 1
    assert len(repo.read_stream("NWD")) == 0
    gate.set()
    await task
    assert len(repo.read_stream("NWD")) == 1
    assert extractor.calls == 1
    await hub.close()


@pytest.mark.parametrize(
    "source_id",
    [
        "businesswire_massive",
        "prnewswire_massive",
        "globenewswire_massive",
        "access_newswire_massive",
        "tmx_newsfile_massive",
        "synoptic_prnewswire",
        "ibkr_broadtape_press",
    ],
)
async def test_real_bus_shares_body_without_normal_terms_or_initialization(tmp_path, source_id):
    from doxagent.message_bus_v2.live import LiveDeliveryWorker, LiveQueue
    from tests.test_content_enrichment_hub import _setup

    repo, bus, _, _ = _setup(tmp_path)
    r = repository(tmp_path)
    reconcile(r, repo, r.config())
    assert repo.get_binding("NWD:businesswire_massive").enabled
    assert r.journal.get("control", "NWD") is None
    repo._nwd_securities = securities()
    bus.live_queue = LiveQueue(bus)
    source = bus.require_source(source_id)
    source = source.model_copy(update={"delivery_mode": "production"})
    repo.save_source(source)
    m = message()
    if source_id in {"synoptic_prnewswire", "ibkr_broadtape_press"}:
        m = m.model_copy(
            update={
                "metadata": {
                    **m.metadata,
                    "media_enrichment": {
                        "publisher_published_at": m.published_at.isoformat(),
                        "publisher_time_precision": "second",
                    },
                }
            }
        )
    rows = bus.live_queue.repository.prepare_input(
        source,
        [("NWD:" + source_id, "NWD", 0)],
        [m],
        observed_at=utc_now().isoformat(),
        unit="HEAD",
    )
    bus.live_queue.repository.accept(rows)
    from dataclasses import replace

    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from tests.test_content_enrichment_hub import _GovernedExtractor

    class PublisherExtractor(_GovernedExtractor):
        async def extract(self, record):
            result = await super().extract(record)
            return replace(
                result,
                diagnostics={
                    **result.diagnostics,
                    "publisher_published_at": m.published_at.isoformat(),
                    "publisher_time_precision": "second",
                },
            )

    hub = ContentEnrichmentHub(repo, bus, extractor=PublisherExtractor())
    await hub.run_once()
    worker = LiveDeliveryWorker(bus)
    await worker.run_available()
    items = repo.read_stream("NWD")
    assert len(items) == 1
    assert items[0].members[0].metadata["nwd"]["candidates"][0]["ticker"] == "MU"
    # Stale NWD-only inputs never enter shared body work.
    old = message(200)
    if source_id in {"synoptic_prnewswire", "ibkr_broadtape_press"}:
        old = old.model_copy(
            update={
                "metadata": {
                    **old.metadata,
                    "media_enrichment": {
                        "publisher_published_at": old.published_at.isoformat(),
                        "publisher_time_precision": "second",
                    },
                }
            }
        )
    assert (
        bus.live_queue.repository.prepare_input(
            source,
            [("NWD:" + source_id, "NWD", 0)],
            [old],
            observed_at=utc_now().isoformat(),
            unit="HEAD",
        )
        == []
    )
    service = NwdService(r, bus, FakeModels())
    service.models.gate.set()
    await service.tick()
    await asyncio.gather(*list(service.active.values()))
    assert len(r.list_cases()) == 1
    assert r.list_cases()[0]["status"] == "INTENT_RECORDED"
    assert r.journal.get("nwd_consumer", "offset") == items[0].item.stream_offset
    await service.close()
    await hub.close()
