"""Offline A/B on the same image/CPU/filesystem. Broker never connects."""
import asyncio
import inspect
import gc
import json
import pathlib
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

from tests.test_fast_lane_live import test_live_output_delivery_intake_broker_and_duplicate_group_use_existing_chain as fixture
from doxagent.trade_execution.intake import ExecutionIntake

source = inspect.getsource(fixture).split('):\n', 1)[1].split('        assert output.record')[0]
source = source.replace('2026,10,9,14', '2026,12,16,12').replace('case.market_trade_date = None', 'case.market_trade_date = clock().date()')
samples = []
loop = asyncio.new_event_loop()
stages = ['fixture_setup']
gc_events = []
gc_started = {}
def observe_gc(phase, info):
    ident = threading.get_ident()
    if phase == 'start':
        gc_started[ident] = time.perf_counter()
    elif ident in gc_started:
        gc_events.append(dict(generation=info['generation'],
            start=gc_started.pop(ident), end=time.perf_counter(), stage=stages[0]))
gc.callbacks.append(observe_gc)
for mixed in [False, True]:
    for iteration in range(int(sys.argv[3]) if len(sys.argv) > 3 else 100):
        scope = dict(fixture.__globals__, tmp_path=pathlib.Path(tempfile.mkdtemp(prefix='b-')))
        exec('if True:\n' + source + '        pass\n    finally: pass', scope)
        output, journal, case, trade, ex, repo, rev, service = (scope[n] for n in
            ['output', 'journal', 'case', 'trade', 'executor', 'repo', 'revision', 'service'])
        broker = ex.broker(rev)
        sync = broker.sync
        broker.sync = lambda: dict(sync(), connection_generation=0)
        broker.resident_account = broker.healthy = broker.account_stream_valid = True
        broker.connection_generation = 0
        broker.resident_snapshot = broker.sync
        loop.run_until_complete(ex._sync(broker, 'DU_TEST'))
        ex.sessions.venue(journal.clock()); ex.sessions.cycle_id(journal.clock())
        intake = ExecutionIntake(journal)
        transactions, stages, stamps = [], ['release'], {}
        original = journal.transaction
        @contextmanager
        def measured(**kwargs):
            start = time.perf_counter()
            stage = stages[0]
            with original(**kwargs) as db:
                acquired = time.perf_counter()
                acquired_cpu = time.thread_time()
                yield db
                commit = time.perf_counter()
            if kwargs.get('write', True):
                transactions.append(dict(stage=stage, wait_ms=(acquired-start)*1000,
                    hold_ms=(time.perf_counter()-acquired)*1000,
                    hold_cpu_ms=(time.thread_time()-acquired_cpu)*1000,
                    body_ms=(commit-acquired)*1000))
        journal.transaction = measured
        send, preview, quote = broker.submit, broker.what_if, broker.quote
        def sent(attempt):
            stamps['submit'] = time.perf_counter()
            stages[0] = 'after_submit'
            return send(attempt)
        def previewed(*args, **kwargs):
            value = preview(*args, **kwargs)
            stamps['preview_return'] = time.perf_counter()
            stages[0] = 'preview_tail'
            return value
        def quoted(*args, **kwargs):
            value = quote(*args, **kwargs)
            if 'submit' not in stamps:  # Working-order observation is after the measured boundary.
                stamps['quote'] = time.perf_counter()
            return value
        broker.submit, broker.what_if, broker.quote = sent, previewed, quoted
        stop, started = threading.Event(), threading.Event()
        errors = []
        competing = []
        def competing_writer():
            # Persistence envelope for independent callback/EXIT/W3/health writers.
            # This does not claim full model-dispatch load equivalence.
            db = sqlite3.connect(journal.path, timeout=1)
            db.execute('PRAGMA synchronous=FULL')
            i = 0
            while not stop.is_set():
                name = ['callback', 'exit', 'w3', 'health'][i % 4]
                start = time.perf_counter()
                db.execute('BEGIN IMMEDIATE'); acquired = time.perf_counter()
                db.execute("INSERT OR REPLACE INTO runtime_values VALUES('benchmark',?,?)", (name, json.dumps({'i':i,'pad':'x'*2048})))
                db.commit()
                competing.append(dict(kind=name, wait_ms=(acquired-start)*1000,
                                      total_ms=(time.perf_counter()-start)*1000))
                started.set(); i += 1; stop.wait(.002)
            db.close()
        def writer():
            try: competing_writer()
            except BaseException as exc:
                errors.append(repr(exc)); started.set()
        thread = threading.Thread(target=writer) if mixed else None
        try:
            # Each trial constructs an entire independent Runtime service. Reclaim
            # discarded fixtures before timing the hot path; GC remains enabled.
            if len(sys.argv) > 2 and sys.argv[2] == 'collect-fixtures':
                gc.collect()
            gc_offset = len(gc_events)
            release_start = time.perf_counter()
            assert output.record(case, trade) == 'READY'
            released = time.perf_counter()
            if mixed:
                # Same input expansion in both builds, outside the timed release.
                with original() as db:
                    identity = 'trade:' + case.case_id
                    value = json.loads(db.execute("SELECT payload FROM runtime_values WHERE namespace='trade_intents' AND key=?", (identity,)).fetchone()[0])
                    value['audit_context']['title'] = 'x' * 32768
                    db.execute("UPDATE runtime_values SET payload=? WHERE namespace='trade_intents' AND key=?", (json.dumps(value),identity))
                thread.start(); assert started.wait(2) and not errors
                release_start = released = time.perf_counter()
            measured_start = release_start
            stages[0] = 'delivery'
            assert loop.run_until_complete(output.deliver(intake)) == 1
            delivered = time.perf_counter()
            stages[0] = 'step'
            loop.run_until_complete(ex.step('trade:' + case.case_id + ':entry'))
            assert len(broker.sent) == 1
            samples.append(dict(mixed=mixed, iteration=iteration,
                p1_from_release_entry_ms=(stamps['submit']-release_start)*1000,
                p1_from_release_commit_ms=(stamps['submit']-released)*1000,
                delivery_ms=(delivered-released)*1000,
                p0_ms=(stamps['submit']-stamps['quote'])*1000,
                preview_tail_ms=(stamps['submit']-stamps['preview_return'])*1000,
                gc_during_critical=[dict(generation=g['generation'],elapsed_ms=(g['end']-g['start'])*1000,
                                        stage=g['stage']) for g in gc_events[gc_offset:]
                                    if g['end']>=measured_start and g['start']<=stamps['submit']],
                transactions=transactions, competitors=competing))
        finally:
            stop.set()
            if thread and thread.ident: thread.join()
            assert not errors, errors
            ex.close(); service.close()
loop.run_until_complete(loop.shutdown_default_executor())
loop.close()
gc.callbacks.remove(observe_gc)

def stats(values):
    values = sorted(values)
    return dict(n=len(values), p50=statistics.median(values), p95=values[int(.95*(len(values)-1))], max=max(values))
summary = {}
for mixed in [False, True]:
    values = [s for s in samples if s['mixed'] == mixed]
    summary[str(mixed)] = {key:stats([v[key] for v in values]) for key in
        ['p1_from_release_entry_ms','p1_from_release_commit_ms','delivery_ms','p0_ms','preview_tail_ms']}
    tx = [t for v in values for t in v['transactions'] if t['stage'] == 'delivery']
    summary[str(mixed)]['delivery_writes_per_intent'] = len(tx)/len(values)
    summary[str(mixed)]['delivery_hold_ms'] = stats([t['hold_ms'] for t in tx])
    competitors = [t for v in values for t in v['competitors']]
    if competitors:
        summary[str(mixed)]['competitor_total_ms'] = stats([t['total_ms'] for t in competitors])
        summary[str(mixed)]['competitor_wait_ms'] = stats([t['wait_ms'] for t in competitors])
print(json.dumps(dict(build=sys.argv[1], summary=summary, samples=samples)))
