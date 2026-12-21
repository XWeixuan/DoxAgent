from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.content_enrichment.native import native_article
from doxagent.message_bus_v2.press_streams import (
    IBKR,
    STREAM_ID,
    SYNOPTIC,
    SynopticStream,
    initial_sources,
    synoptic_message,
)
from doxagent.message_bus_v2.schema import TickerSourceBinding, utc_now


def post(body=None):
    return {
        "id": "post-1",
        "streamId": STREAM_ID,
        "createdAt": utc_now().isoformat(),
        "vendorMetadata": {
            "headline": "Aurora signs new driverless trucking agreement",
            "companyName": "Aurora Innovation",
            "url": "https://www.prnewswire.com/news-releases/aurora-123.html",
            "body": body
            or (
                "Aurora signed a contract to deploy autonomous trucks. " * 12
                + "Contact: media@example.com"
            ),
        },
    }


def owner():
    s = next(s for s in initial_sources() if s.source_id == SYNOPTIC)
    b = TickerSourceBinding(binding_id="AUR:" + SYNOPTIC, ticker="AUR", source_id=SYNOPTIC)
    config = SimpleNamespace(
        sources={SYNOPTIC: s}, bindings={b.binding_id: b}, terms={}, allowed=lambda *a, **k: True
    )
    async def persist(operation, *args, _lane_priority=1, **kwargs):
        return operation(*args, **kwargs)
    return SimpleNamespace(
        config=config,
        _control=None,
        store=SimpleNamespace(meta=lambda *a: None, capture_stream=lambda *a: None),
        persist=persist,
    )


def test_preview_time_is_not_publisher_time_and_company_is_matchable():
    m = synoptic_message(post())
    assert m.publication_time_basis == "UNKNOWN_FIRST_SEEN"
    assert m.summary == "Aurora Innovation" and m.title.startswith("Aurora")
    assert native_article(m) is not None
    assert m.metadata["preview_delay_seconds"] == 10


@pytest.mark.parametrize("body", ["A truncated article...", "x" * 4000, "<p>" + "x" * 800 + "</p>"])
def test_incomplete_or_unverified_bodies_require_existing_prn_completion(body):
    m = synoptic_message(post(body))
    assert native_article(m) is None and m.body


def test_unrelated_stream_and_untrusted_urls_rejected():
    p = post()
    p["streamId"] = "other"
    assert synoptic_message(p) is None
    p = post()
    p["vendorMetadata"]["url"] = "https://evil.invalid/story"
    assert synoptic_message(p) is None


@pytest.mark.asyncio
async def test_rest_and_stream_replay_capture_once_and_roster_revocation():
    o = owner()
    calls = []
    o.store.capture_stream = lambda *a: calls.append(a)
    s = SynopticStream(o)
    p = post()
    m = synoptic_message(p)
    await s.capture(m)
    await s.capture(synoptic_message(p))
    assert len(calls) == 1
    assert calls[0][2]["targets"][0]["ticker"] == "AUR"
    assert calls[0][2]["result"]["messages"][0]["body"] == m.body
    o.config.bindings = {}
    await s.capture(synoptic_message(post("Changed body")))
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_capture_failure_not_acknowledged_and_rest_scope_explicit():
    o = owner()
    s = SynopticStream(o)
    o.store.capture_stream = lambda *a: (_ for _ in ()).throw(OSError("disk busy"))
    with pytest.raises(OSError):
        await s.capture(synoptic_message(post()))
    assert not s.seen
    o.store.capture_stream = lambda *a: None
    response = SimpleNamespace(
        raise_for_status=lambda: None, json=lambda: {"items": [post()], "delaySeconds": 10}
    )
    await s.recover(SimpleNamespace(get=AsyncMock(return_value=response)))
    assert len(s.seen) == 1


def test_broadtape_contract_and_generic_ticks_leave_ticker_subscription_intact(monkeypatch):
    import sys

    from doxagent.message_bus_v2.ibkr_news import IbkrNewsGateway
    from doxagent.settings import DoxAgentSettings

    monkeypatch.setitem(sys.modules, "ibapi.contract", SimpleNamespace(Contract=SimpleNamespace))
    g = IbkrNewsGateway(DoxAgentSettings(_env_file=None))
    g._conids["AUR"] = 123
    requests = []
    app = SimpleNamespace(
        providers=[("DJ-N", "Dow Jones")], reqMktData=lambda *a: requests.append(a)
    )
    g._subscribe(app, "AUR")
    g._subscribe(app, "__broadtape__")
    g._subscribe(app, "__broadtape__")
    assert len(requests) == 2 and len(g._subscriptions) == 2
    c = requests[1][1]
    assert (c.conId, c.symbol, c.secType, c.exchange) == (86710292, "DJ:N_PRL", "NEWS", "DJ")
    assert requests[1][2] == "mdoff,292" and requests[0][2] == "mdoff,292:DJ-N"


def test_broadtape_shares_dowjones_article_identity_with_ticker_source():
    from doxagent.message_bus_v2.ibkr_identity import story_id
    from doxagent.message_bus_v2.ibkr_news import IbkrNewsAdapter
    from doxagent.settings import DoxAgentSettings

    adapter = IbkrNewsAdapter(DoxAgentSettings(_env_file=None), gateway=SimpleNamespace())
    try:
        row = {
            "providerCode": "DJ-N",
            "articleId": "DJ-N$abcdef",
            "headline": "Press Release: Aurora contract",
            "time": int(utc_now().timestamp() * 1000),
            "articleType": 0,
            "articleText": "Contract text. " * 50,
        }
        m = adapter._result(
            SimpleNamespace(requested_at=utc_now(), checkpoint={}), [row], {}
        ).messages[0]
        assert story_id(m, IBKR) == story_id(m, "ibkr_news")
    finally:
        adapter._sdk_executor.shutdown()


def test_global_binding_configuration_idempotent_without_lifecycle_or_term_mutation(tmp_path):
    from scripts.ops.configure_press_streams import configure
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.db")
    before = repo.list_ticker_states()
    first = configure(bus, ["AUR"])
    saved = [b.model_dump(mode="json") for b in repo.list_bindings()]
    configure(bus, ["AUR"])
    assert saved == [b.model_dump(mode="json") for b in repo.list_bindings()]
    assert before == repo.list_ticker_states()
    for t in first["tickers"]:
        assert (
            repo.get_binding(t + ":" + IBKR).enabled
            and repo.get_binding(t + ":" + SYNOPTIC).enabled
        )


def test_synoptic_and_direct_prn_reuse_the_same_body_cache_identity():
    from doxagent.message_bus_v2.body_results import article_key

    message = synoptic_message(post())
    direct = message.model_copy(
        update={"metadata": {"language": "en", "identity_evidence": {"url_kind": "article"}}}
    )
    assert article_key(message, SYNOPTIC) == article_key(direct, "prnewswire_massive")


@pytest.mark.asyncio
async def test_guest_lifetime_returns_for_reconnect_without_an_extra_receive():
    import asyncio

    s = SynopticStream(owner())
    ws = SimpleNamespace(recv=AsyncMock())
    await s.read_socket(ws, asyncio.Event(), asyncio.get_running_loop().time() - 871)
    ws.recv.assert_not_called()


@pytest.mark.asyncio
async def test_synoptic_reuses_governed_prn_policy_without_changing_source_identity():
    from doxagent.content_enrichment.extractor import SharedContentExtractor
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord, MediaExtractionResult

    extractor = object.__new__(SharedContentExtractor)
    import asyncio

    extractor.start = AsyncMock()
    extractor._session = object()
    extractor._semaphore = asyncio.Semaphore(1)
    extractor._pipeline = object()
    extractor._pipeline_enabled = True
    extractor._disabled_hosts = set()
    record = MediaEnrichmentRecord(
        "s", "r", SYNOPTIC, "AUR", "Headline", "", post()["vendorMetadata"]["url"]
    )
    called = []

    async def fetch(r):
        called.append(r)
        return MediaExtractionResult(record=r, content="full body", diagnostics={"outcome": "FULL"})

    extractor._managed_pipeline = SimpleNamespace(extract=fetch)
    result = await extractor.extract_version(record, "body_v2.2")
    assert called[0].source_id == "prnewswire_massive"
    assert (
        result.record.source_id == SYNOPTIC
        and result.diagnostics["reused_source_policy"] == "prnewswire_massive"
    )


def test_stream_health_reports_connection_not_fake_poll_latency(monkeypatch):
    from doxagent.message_bus_v2.collection_plane import observability as obs

    at = utc_now().isoformat()
    store = SimpleNamespace(
        head_rows=lambda **k: [],
        get_meta=lambda key, default=None: (
            {
                "state": "CONNECTED",
                "at": at,
                "bindings": ["AUR:" + SYNOPTIC],
                "active_bindings": ["AUR:" + SYNOPTIC],
            }
            if key == SYNOPTIC + ":stream"
            else {}
        ),
    )
    monkeypatch.setattr(obs, "store_from_environment", lambda: store)
    state = obs.binding_states(["AUR"])["AUR:" + SYNOPTIC]
    assert state["status"] == "succeeded" and state["last_latency_ms"] is None
    assert state["observation_basis"] == "PUSH_CONNECTION"


def test_massive_mode_uses_only_massive_rules_and_defers_running_missing_terms(tmp_path):
    from doxagent.message_bus_v2.massive_relevance import uses_massive_rules
    from doxagent.message_bus_v2.schema import AcquisitionMode, TickerMonitoringState
    from scripts.ops.configure_press_streams import configure
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.db")
    repo.save_ticker_state(TickerMonitoringState(ticker="MU", profile_version=1))
    result = configure(bus, ["MU"])
    assert result["waiting_for_massive_terms"] == ["MU"]
    for sid in (IBKR, SYNOPTIC):
        source = repo.get_source(sid)
        assert source.acquisition_mode is AcquisitionMode.MASSIVE_DISTRIBUTION
        assert uses_massive_rules(source) and not source.distribution_policy.jev_enabled
        assert not repo.get_binding("MU:" + sid).enabled


def test_provisional_distribution_source_is_migrated_to_massive(tmp_path):
    from doxagent.message_bus_v2.schema import AcquisitionMode, UpdateActor
    from scripts.ops.configure_press_streams import configure
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.db")
    bus.update_source(IBKR, {"acquisition_mode": "by_distribution"}, actor=UpdateActor.USER)
    configure(bus, ["AUR"])
    assert repo.get_source(IBKR).acquisition_mode is AcquisitionMode.MASSIVE_DISTRIBUTION
    before = repo.get_binding("AUR:" + IBKR).version
    configure(bus, ["AUR"])
    assert repo.get_binding("AUR:" + IBKR).version == before


def test_future_ticker_defaults_preconfigure_massive_without_starting_monitoring(tmp_path):
    from doxagent.message_bus_v2.schema import UpdateActor
    from tests.fixtures.message_bus_v2 import _bus

    repo, bus = _bus(tmp_path / "bus.db")
    bus.materialize_default_bindings("NEW", actor=UpdateActor.SYSTEM)
    assert repo.get_ticker_state("NEW") is None
    for sid in (IBKR, SYNOPTIC):
        assert repo.get_binding("NEW:" + sid) is not None
