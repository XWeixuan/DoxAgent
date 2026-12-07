"""Finite Fact attempts, distinct from local artifact/publication recovery."""


class InvalidModelBundle(ValueError):
    code = 'O2_MODEL_OUTPUT_INVALID'


def failed_page(library, runtime, snapshot, task, runner, error, *, journal, worker_receipt=None, expired=False):
    # Only definitive model failures may spend the one next-period retry.
    # Identity, transport, storage and publication errors retain original work.
    operation = getattr(runner, 'operation', '')
    receipt = worker_receipt or {}
    model_failure = (operation == 'o2-execute' and receipt.get('status') == 'failed'
                     and receipt.get('error_code') in {'CODEX_TURN_TIMEOUT','CODEX_TURN_FAILED','CODEX_START_TIMEOUT'}
                     and not receipt.get('cleanup_error'))
    model_failure |= isinstance(error, InvalidModelBundle)
    if not model_failure:
        from datetime import datetime, timedelta
        recovery=task['receipt'].get('o2_recovery') or {}
        now=journal.clock()
        if recovery.get('snapshot_id') != snapshot.snapshot_id:
            journal.checkpoint(task,o2_recovery=dict(snapshot_id=snapshot.snapshot_id,
                               until=(now+timedelta(seconds=300)).isoformat()))
            return None
        if now < datetime.fromisoformat(recovery['until']):
            return None
    batch = library.get_delta_batch_for_snapshot(snapshot.runtime_scope, snapshot.snapshot_id)
    if batch is None:
        if model_failure:
            return None  # No proven accepted model attempt for this input.
        outcomes=library.drop_unpublished(snapshot.runtime_scope,[a.runtime_atomic_id for a in snapshot.atomics])
        runtime.settle_o2_outcomes(outcomes)
        return outcomes
    outcomes = library.settle_failed_attempt(batch, retry=model_failure and not expired)
    runtime.settle_o2_outcomes(outcomes, retry_period=task['inputs']['cutoff'])
    return outcomes


def reconcile_bridges(runtime, library, ticker, active_version):
    """ACK only versions already visible, in a single header read per batch."""
    headers=runtime.o2_bridge_headers(ticker)
    if not headers:return 0
    ids=[r[0] for r in headers];marks=','.join('?' for _ in ids)
    head=library.published_version(ticker)
    if active_version>=head:
        runtime.settle_o2_outcomes(dict(headers),activate=True)
        return len(headers)
    with library._read() as db:
        covered={r[0] for r in db.execute(
            "SELECT m.runtime_atomic_id FROM runtime_atomic_mappings m LEFT JOIN delta_batches b "
            "ON b.batch_id=m.last_delta_batch WHERE m.runtime_scope=? AND m.runtime_atomic_id IN ("+marks+") "
            "AND m.disposition IN ('PUBLISHED_FACT','DUPLICATE_FACT') AND coalesce(b.published_version,?)<=?",
            ('runtime-v2:'+ticker,*ids,head,active_version))}
    runtime.settle_o2_outcomes({k:v for k,v in headers if k in covered},activate=True)
    return len(covered)


def period_expired(journal, task):
    if not task['inputs'].get('period235'):
        return False
    from datetime import datetime
    from .fact_periods import period
    with journal.transaction(write=False, expand=False) as db:
        start, _ = period(db, journal.clock())
    return datetime.fromisoformat(task['inputs']['cutoff']) < start


def expire_unstarted(runtime,library,journal,task):
    with journal.transaction() as db:journal.fence(db,task)
    for _ in range(10):
        identities=runtime.expired_o2_candidates(task['ticker'],task['inputs']['cutoff'])
        if not identities:break
        runtime.settle_o2_outcomes(library.drop_unpublished('runtime-v2:'+task['ticker'],identities))
    from .normal_o2 import legacy_final_ids
    identities=legacy_final_ids(task)
    for offset in range(0,len(identities),100):
        runtime.settle_o2_outcomes(library.drop_unpublished('runtime-v2:'+task['ticker'],identities[offset:offset+100]))
