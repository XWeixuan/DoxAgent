import json
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.sec_edgar.adapter import SecEdgarAdapter
from doxagent.message_bus_v2.sec_edgar.latest import (
    LatestFilings,
    entry_key,
    initial_source,
    parse_atom,
    parse_html,
)
from doxagent.message_bus_v2.schema import SharedPollContext, TickerSourceBinding, utc_now
from tests.test_sec_edgar import FakeHttp, index_html, body_http, context, submissions

P = Path(__file__).parent / "fixtures/sec_latest"


@asynccontextmanager
async def permit():
    yield


def atom(rows):
    return (
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        + "".join(
            f"<entry><title>{r['form']} - Test Company ({r['cik']}) (Filer)</title>"
            f'<link rel="alternate" href="https://www.sec.gov/Archives/edgar/data/{int(r["cik"])}/{r["acc"].replace("-", "")}/{r["acc"]}-index.html"/>'
            f'<category term="{r["form"]}"/><updated>{r["at"]}</updated></entry>'
            for r in rows
        )
        + "</feed>"
    ).encode()


def row(i=1, cik="0001819994", form="8-K"):
    return dict(acc=f"0001819994-26-{i:06d}", cik=cik, form=form, at=utc_now().isoformat())


def ctx(cp=None):
    b = TickerSourceBinding(
        binding_id="RKLB:sec_edgar",
        ticker="RKLB",
        source_id="sec_edgar",
        source_parameters={"cik": "1819994"},
    )
    return SharedPollContext(
        run_id="test",
        source=initial_source(),
        acquisition_unit="LATEST:atom",
        checkpoint=cp or {"initialized": True, "head_keys": ["old-anchor"]},
        bindings=[b],
        request_permit=permit,
    )


def idx(items="1.01"):
    return (
        b'<div class="infoHead">Items</div><div class="info">Item '
        + items.encode()
        + b"</div>"
        + index_html()
    )


def test_actual_sec_html_and_atom_have_exact_cik_accession_and_utc():
    a = parse_html((P / "current.html").read_bytes())
    b = parse_atom((P / "current.atom").read_bytes())
    assert len(a) > 90 and len(b) == 100
    aa = {entry_key(r): r for r in a}
    bb = {entry_key(r): r for r in b}
    assert len(aa.keys() & bb.keys()) > 90
    for key in aa.keys() & bb.keys():
        assert aa[key]["acceptance_at"] == bb[key]["acceptance_at"]
        assert aa[key]["form"] == bb[key]["form"]
    assert a[0]["acceptance_at"].endswith("+00:00")


async def test_cik_filter_precedes_index_and_item_filter_uses_existing_scope():
    rows = [row(1), row(2, cik="0000000123"), row(3, form="10-Q")]
    fake = FakeHttp(lambda url: atom(rows) if "getcurrent" in url else idx("2.02"))
    worker = LatestFilings(SimpleNamespace(cik_for=AsyncMock()))
    worker._http = fake
    result = await worker.poll(
        ctx({"initialized": True, "head_keys": [entry_key(parse_atom(atom([rows[1]]))[0])]})
    )
    assert not result.messages
    assert len([u for u, _ in fake.calls if "getcurrent" not in u]) == 1
    assert not result.acquisition_metadata["pending_metadata"]


async def test_new_filing_captured_without_keyword_terms_and_index_reused():
    fake = FakeHttp(
        lambda u: atom([row(1), row(2, cik="0000000123")]) if "getcurrent" in u else idx()
    )
    owner = SimpleNamespace(cik_for=AsyncMock())
    w = LatestFilings(owner)
    w._http = fake
    context = ctx({"initialized": True, "head_keys": ["0000000123:0001819994-26-000002"]})
    result = await w.poll(context)
    assert len(result.messages) == 1
    m = result.messages[0]
    assert m.metadata["sec_latest"]["target_tickers"] == ["RKLB"]
    assert m.metadata["sec_filing"]["selected_items"] == ["1.01"]
    assert [opts for url,opts in fake.calls if 'getcurrent' not in url][0]['priority'] is True
    assert m.url.endswith("/main.htm") and "sec_latest_index" in m.metadata
    again = await w.poll(context.model_copy(update={"checkpoint": result.next_checkpoint}))
    assert not again.messages and len(fake.calls) == 3


async def test_cold_snapshot_is_baseline_and_first_empty_snapshot_does_not_suppress_future():
    fake = FakeHttp(
        lambda _: atom([dict(row(1), at=(utc_now() - timedelta(minutes=1)).isoformat())])
    )
    w = LatestFilings(SimpleNamespace())
    w._http = fake
    result = await w.poll(ctx({}).model_copy(update={"checkpoint": {}}))
    assert not result.messages and len(fake.calls) == 1
    assert result.next_checkpoint["initialized"]


async def test_gap_pages_emit_head_before_recovery_and_continue_without_false_completion():
    rows = {0: [row(1)], 100: [row(2)], 200: [row(3)], 300: [row(4)], 400: [row(5)]}

    async def get(url, **kw):
        from urllib.parse import parse_qs, urlsplit

        if "getcurrent" not in url:
            return 200, {}, idx()
        n = int(parse_qs(urlsplit(url).query).get("start", ["0"])[0])
        calls.append(n)
        if n:
            assert emitted  # no head-of-line delay behind recovery
        return 200, {}, atom(rows[n])

    calls = []
    emitted = []
    w = LatestFilings(SimpleNamespace())
    w._http = SimpleNamespace(get=get)
    c = ctx()
    c.on_page = AsyncMock(side_effect=lambda messages, **kw: emitted.extend(messages))
    result = await w.poll(c)
    assert calls == [0, 100, 200, 300] and not result.window_done
    assert result.next_checkpoint["head_keys"] == ["old-anchor"]
    assert result.next_checkpoint["recovery_offset"] == 400
    assert len(result.next_checkpoint["seen"]) == 4


@pytest.mark.parametrize("latest_first", [False, True])
async def test_sibling_entries_share_one_body_work_and_one_ticker_delivery(tmp_path, latest_first):
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.message_bus_v2.live import LiveQueue

    repo = MessageBusV2Repository(tmp_path / "bus.db")
    bus = MessageBusV2Service(repo)
    bus.bootstrap()
    bus.start_ticker("RKLB")
    bus.live_queue = LiveQueue(bus)
    original = (
        await SecEdgarAdapter(FakeHttp(lambda _: json.dumps(submissions()).encode())).poll(
            context()
        )
    ).messages[0]
    source = repo.get_source("sec_edgar")
    binding = repo.get_binding("RKLB:sec_edgar")
    sibling = original.model_copy(
        update={
            "metadata": {
                **original.metadata,
                "sec_latest": {
                    "cik": "0001819994",
                    "accession": original.external_id,
                    "target_tickers": ["RKLB"],
                    "channel": "atom",
                },
                "identity_evidence": {
                    "id_kind": "stable_article",
                    "url_kind": "article",
                    "mutable": False,
                },
            }
        }
    )
    sibling.metadata.pop("provider_version", None)
    sibling.metadata["identity_evidence"].pop("provider_version", None)
    live = bus.live_queue.repository
    for m in [sibling, original, sibling] if latest_first else [original, sibling, original]:
        rows = live.prepare_input(
            source,
            [(binding.binding_id, "RKLB", 0)],
            [m],
            observed_at=utc_now().isoformat(),
            unit="HEAD",
        )
        live.accept(rows)
    with repo._connect() as db:
        assert db.execute("select count(*) from live_articles").fetchone()[0] == 1
        a = db.execute("select input_revision,attempt from live_articles").fetchone()
        assert a[0] == 1 and a[1] == 0
        from doxagent.message_bus_v2.dispatch_store import DispatchStore

        key = db.execute("select article_key from live_articles").fetchone()[0]
        assert list(DispatchStore.article(db, key)) == ["RKLB"]
    from doxagent.content_enrichment.service import ContentEnrichmentHub
    from doxagent.message_bus_v2.sec_edgar.body import SecBodyReader
    from doxagent.message_bus_v2.live import LiveDeliveryWorker

    hub = ContentEnrichmentHub(repo, bus)
    fake = body_http()
    hub.sec_body_reader = SecBodyReader(fake)
    worker = LiveDeliveryWorker(bus)

    async def forbidden(*args, **kwargs):
        raise AssertionError("SEC issuer feed invoked relevance model")

    worker.classify = forbidden
    try:
        await hub.run_once()
        await worker.run_available()
        for m in [original, sibling]:
            live.accept(
                live.prepare_input(
                    source,
                    [(binding.binding_id, "RKLB", 0)],
                    [m],
                    observed_at=utc_now().isoformat(),
                    unit="LATEST:atom",
                )
            )
        await hub.run_once()
        await worker.run_available()
        with repo._connect() as db:
            assert (
                db.execute("select count(*) from stream_items where ticker='RKLB'").fetchone()[0]
                == 1
            )
        assert len(fake.calls) == 3  # one index + primary + economic exhibit, once
    finally:
        await hub.close()
    repo.close()


def test_global_budget_allows_50_tickers_10_seconds_and_shared_latest_body(tmp_path, monkeypatch):
    from doxagent.message_bus_v2.sec_edgar.http import SecHttp

    monkeypatch.setenv("SEC_USER_AGENT", "DoxAgent ops@doxagent.test")
    monkeypatch.setattr("doxagent.message_bus_v2.sec_edgar.http.time.time", lambda: 1000.0)
    readers = [
        SecHttp("discovery", rate_root=tmp_path),
        SecHttp("body", rate_root=tmp_path),
        SecHttp("latest", rate_root=tmp_path),
    ]
    waits = [readers[i % 3]._reserve(priority=True)[0] for i in range(90)]
    assert waits[-1] == pytest.approx(89 / 9)
    assert all(b - a == pytest.approx(1 / 9) for a, b in zip(waits, waits[1:]))
