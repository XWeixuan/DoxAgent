"""The no-terms strategy must be safe before CaptureBridge, including shared streams."""

from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.press_streams import IBKR, SYNOPTIC, PressStream, initial_sources
from doxagent.message_bus_v2.schema import TickerSourceBinding
from tests.test_content_enrichment_hub import _message


@pytest.mark.parametrize("sid", [IBKR, SYNOPTIC])
async def test_shared_stream_keeps_normal_capture_with_nwd_none_terms(sid):
    source = next(s for s in initial_sources() if s.source_id == sid)
    bindings = [
        TickerSourceBinding(binding_id=t + ":" + sid, ticker=t, source_id=sid)
        for t in ("MU", "NWD")
    ]
    saved = []

    def capture(source, targets, payload, observed, session):
        saved.append(payload)

    async def persist(operation, *args, **kwargs):
        return operation(*args)

    owner = SimpleNamespace(
        config=SimpleNamespace(
            sources={sid: source},
            bindings={b.binding_id: b for b in bindings},
            terms={"MU": (7, {}), "NWD": None},
            allowed=lambda *args, **kwargs: True,
        ),
        _control=None,
        store=SimpleNamespace(capture_stream=capture),
        persist=persist,
    )
    stream = PressStream(owner, sid)
    message = _message(1, body="Micron press release")
    await stream.capture(message)
    await stream.capture(message)
    assert len(saved) == 1
    assert {t["ticker"]: t["terms_revision"] for t in saved[0]["targets"]} == {"MU": 7, "NWD": 0}


async def test_nwd_extends_shared_poll_roster_without_another_physical_plan(tmp_path):
    from doxagent.nwd import SOURCES
    from doxagent.nwd.bus import reconcile
    from doxagent.nwd.repository import NwdRepository
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from tests.test_message_collection_plane import setup_plane

    repo, bus, worker, _, store = setup_plane(tmp_path)
    config = worker.config_loader(None)
    config.sources.clear()
    config.bindings.clear()
    for sid in SOURCES:
        source = repo.get_source(sid).model_copy(
            update={"enabled": True, "delivery_mode": "production"}
        )
        repo.save_source(source)
        config.sources[sid] = source
        binding = TickerSourceBinding(
            binding_id="MU:" + sid,
            ticker="MU",
            source_id=sid,
            polling=source.default_polling_config,
        )
        repo.save_binding(binding)
        config.bindings[binding.binding_id] = binding
    config.terms = {"MU": (1, {})}
    try:
        await worker.refresh(seeds=True)
        before = {key: [b.ticker for b in value[1]] for key, value in worker.desired.items()}
        assert len(before) >= 5
        r = NwdRepository(RuntimeJournal(tmp_path / "runtime.sqlite3"))
        r.configure({"enabled": True}, 0)
        reconcile(r, repo, r.config())
        config.bindings.update({b.binding_id: b for b in repo.list_bindings(ticker="NWD")})
        config.terms["NWD"] = None
        await worker.refresh()
        assert set(worker.desired) == set(before)
        for _key, (_, targets, _, _) in worker.desired.items():
            assert {b.ticker for b in targets} == {"MU", "NWD"}
        assert not any(key[0] in {IBKR, SYNOPTIC} for key in worker.desired)
    finally:
        await worker._storage.close()
        worker._configuration_reader.shutdown(wait=True)
        store.close()
        repo.close()
