"""Shared SQL admission and durable-owner regressions; no external providers."""
import asyncio
import sqlite3
from datetime import UTC, datetime
from threading import Event

import pytest

from doxagent.control_io import write_io, write_io_sync
from doxagent.persistent_runtime_v2.journal import RuntimeJournal
from doxagent.v2_read.outbox import SourceOutbox


@pytest.mark.asyncio
async def test_sql_fifo_does_not_starve_earlier_prerequisite(tmp_path):
    entered, release = Event(), Event()
    order = []
    def block():
        entered.set()
        assert release.wait(5)
    first = asyncio.create_task(write_io(tmp_path/'db', block))
    assert await asyncio.to_thread(entered.wait, 2)
    prerequisite = asyncio.create_task(write_io(tmp_path/'db', lambda: order.append('prepare'), priority=1))
    await asyncio.sleep(.01)
    results = [asyncio.create_task(write_io(tmp_path/'db', lambda: order.append('result'), priority=0)) for _ in range(8)]
    await asyncio.sleep(.01)
    release.set()
    await asyncio.gather(first, prerequisite, *results)
    assert order[0] == 'prepare'


def test_sync_owner_preserves_context_and_rejects_recursion(tmp_path):
    from contextvars import ContextVar
    marker = ContextVar('business_owner')
    marker.set('current')
    def unit():
        with pytest.raises(RuntimeError, match='itself'):
            write_io_sync(tmp_path/'db', lambda: None)
        return marker.get()
    assert write_io_sync(tmp_path/'db', unit) == 'current'


@pytest.mark.asyncio
async def test_sync_owner_cannot_block_event_loop(tmp_path):
    with pytest.raises(RuntimeError, match='event loop'):
        write_io_sync(tmp_path/'db', lambda: None)


def test_technical_cdc_keeps_owner_and_native_reference(tmp_path):
    journal = RuntimeJournal(tmp_path/'runtime.db')
    source = SourceOutbox(journal.path, 'runtime')
    source.migrate(tables=('runtime_values',))
    value = {'prompt': 'x'*20000}
    journal.set('worker_requests', 'request', value)
    assert journal.get('worker_requests', 'request') == value
    with sqlite3.connect(journal.path) as db:
        assert db.execute('SELECT count(*) FROM v2_source_outbox').fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM artifact_ref WHERE owner_type='runtime_values'").fetchone()[0] == 1
    journal.set('trade_intents', 'trade', {'decision':'LONG'})
    assert source.head() > 0


def test_empty_actions_do_not_read_state():
    from types import SimpleNamespace
    from doxagent.persistent_runtime_v2.message_pin import apply_pin_actions
    from doxagent.persistent_runtime_v2.policy_watch import apply_v4_actions
    class NoSQL:
        def execute(self, *args):
            raise AssertionError('empty action queried state')
    assert apply_pin_actions(NoSQL(), case=None, actions=[], frozen={}, now=None) == []
    assert apply_v4_actions(NoSQL(), case=None, result=SimpleNamespace(watch_actions=[]), frozen={}, now=None) == []


@pytest.mark.asyncio
async def test_queue_wait_does_not_spend_execution_retry_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from doxagent import control_io
    tick = [0.0]
    monkeypatch.setattr(control_io, 'time', SimpleNamespace(monotonic=lambda: tick[0]))
    entered, release = Event(), Event()
    calls = []
    def block():
        entered.set()
        assert release.wait(5)
    def transient():
        calls.append(True)
        if len(calls) == 1:
            raise sqlite3.OperationalError('database is locked')
        return 'committed'
    first = asyncio.create_task(write_io(tmp_path/'retry', block))
    assert await asyncio.to_thread(entered.wait, 2)
    pending = asyncio.create_task(write_io(tmp_path/'retry', transient, retry=True))
    await asyncio.sleep(.01)
    tick[0] = 35
    release.set()
    assert await pending == 'committed'
    await first
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_ingress_header_keeps_identity_and_claim_freezes_full_body(tmp_path):
    from tests.fixtures.message_bus_v2 import _bus, _input
    from doxagent.persistent_runtime_v2.schema import SourceMessageEnvelope
    from doxagent.persistent_runtime_v2.message_content import prepare_message_inputs
    repo, bus = _bus(tmp_path/'bus.db')
    bus.start_ticker('MU')
    binding = repo.get_binding('MU:benzinga_news')
    body = '\n'.join(f'Micron signed customer contract number {n} for memory shipments.' for n in range(600))
    await bus.accept_message(source=repo.get_source(binding.source_id), binding=binding,
                             message=_input('header', body=body, published_at=datetime.now(UTC)), bootstrap=False)
    full = repo.read_stream('MU')[0]
    thin = repo.read_stream('MU', headers_only=True)[0]
    original = SourceMessageEnvelope.from_stream_item(full)
    source = SourceMessageEnvelope.from_stream_item(thin)
    assert source.source_message_id == original.source_message_id
    assert source.member_message_ids == original.member_message_ids
    assert source.snapshot.body == ''
    prepared = prepare_message_inputs({'mode':'REALTIME','source':source.model_dump(mode='json')}, path=repo.path)
    assert SourceMessageEnvelope.model_validate(prepared['source']).snapshot == original.snapshot
    assert prepare_message_inputs(prepared, path=repo.path) == prepared


@pytest.mark.asyncio
async def test_ready_request_and_control_dispatch_rollback_together(tmp_path, monkeypatch):
    from tests.test_persistent_runtime_worker_receipts import _Worker, _request
    from doxagent.persistent_runtime_v2.worker_receipts import ReceiptWorker
    from doxagent.v2_control.repository import ControlRepository
    journal = RuntimeJournal(tmp_path/'runtime.db')
    with journal.transaction() as db:
        db.execute('CREATE TABLE runtime_v2_w3_threads(record_id TEXT PRIMARY KEY, thread_id TEXT, workspace TEXT)')
        db.execute("INSERT INTO runtime_v2_w3_threads VALUES('record',NULL,NULL)")
    worker = _Worker()
    receipt = ReceiptWorker(worker, journal, 'scope', case_id='case', ready_binding=('thread','workspace','record'))
    request = _request('gpt-6-luna','trade').model_copy(update={'task_phase':'trade_decision'})
    original = ControlRepository.dispatch_in_transaction
    def reject(*args, **kwargs):
        raise ValueError('dispatch rejected')
    monkeypatch.setattr(ControlRepository, 'dispatch_in_transaction', reject)
    with pytest.raises(ValueError, match='dispatch rejected'):
        await receipt.run(request)
    assert not worker.requests
    assert journal.get('worker_requests', receipt.last_identity) is None
    with journal.transaction(write=False) as db:
        assert db.execute("SELECT thread_id FROM runtime_v2_w3_threads").fetchone()[0] is None
    monkeypatch.setattr(ControlRepository, 'dispatch_in_transaction', original)
    await receipt.run(request)
    assert len(worker.requests) == 1
    assert journal.get('worker_requests', receipt.last_identity)['idempotency_key'] == worker.requests[0].idempotency_key
    with journal.transaction(write=False) as db:
        assert db.execute("SELECT thread_id FROM runtime_v2_w3_threads").fetchone()[0] == 'thread'


@pytest.mark.asyncio
async def test_large_worker_request_is_not_expanded_by_terminal_writer(tmp_path, monkeypatch):
    from tests.test_persistent_runtime_worker_receipts import _Worker, _request
    from doxagent.persistent_runtime_v2.worker_receipts import ReceiptWorker
    from doxagent.control_io import SHORT_WRITE
    from doxagent.v2_read.content_files import ContentFiles
    journal = RuntimeJournal(tmp_path/'runtime.db')
    original = ContentFiles.read
    def checked_read(self, *args, **kwargs):
        assert not SHORT_WRITE.get(), 'Native content read on SQL owner'
        return original(self, *args, **kwargs)
    monkeypatch.setattr(ContentFiles, 'read', checked_read)
    worker = _Worker()
    receipt = ReceiptWorker(worker, journal, 'scope')
    request = _request('gpt-6-luna','trade').model_copy(update={'prompt':'frozen context '*10000})
    job = await receipt.run(request)
    assert journal.get('worker_receipts', receipt.last_identity)['job_id'] == job.job_id
    assert journal.get('worker_requests', receipt.last_identity)['prompt'] == request.prompt
