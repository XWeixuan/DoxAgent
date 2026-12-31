"""Fast W3 uses the existing Effect owner, phase records, Worker and output commit."""

import asyncio
from datetime import datetime
from functools import partial
from types import SimpleNamespace

from .fencing import assert_write_lease
from .fast_lane import branch_case, expired
from .fast_race import TradeRace
from .journal import digest, encode
from .schema import RuntimeEffect, RuntimeSideEffect, W3ContextVersionPin
from .w3 import W3Error, W3PreparedContext
from .w3_context import build_case_payload, case_labels, global_snapshot
from .w3_contracts import OPERATIONS_PHASE, TRADE_PHASE, contract_models
from .w3_v6 import prepare_recent_trade


def retryable_failure(error):
    """Retry transport loss once with the same durable identity."""
    import httpx

    from doxagent.codex_runtime.errors import WorkerUnavailable

    from .journal import is_sqlite_contention

    return (isinstance(error, (httpx.RequestError, WorkerUnavailable))
            or isinstance(error, httpx.HTTPStatusError)
            and (error.response.status_code >= 500 or error.response.status_code in {408, 429})
            or is_sqlite_contention(error)
            or getattr(error, 'code', None) in {
                'w3_dispatch_unknown', 'w3_template_initializing', 'w3_prepare_pending',
                'w3_provider_paused',
            })


class FastW3Execution:
    def __init__(self, execution):
        self.execution = execution
        self.agent = execution.agent
        self.registry = execution.registry
        self.journal = execution.journal

    async def _call(self, function, *args, **kwargs):
        """Only short host operations use a thread; external waits stay on the loop."""
        while True:
            try:
                return await asyncio.to_thread(function, *args, **kwargs)
            except W3Error as exc:
                future = getattr(exc, 'pending_future', None)
                if future is None:
                    raise
                await asyncio.wrap_future(future)

    async def _phase(self, **kwargs):
        run = getattr(self.agent, '_run_phase', None)
        return await run(**kwargs) if run else await self._call(self.agent.run_phase, **kwargs)

    async def _thread(self, case, phase, stage):
        owned = await self._call(self.registry.bound, case.case_id, phase)
        profile, new_entry, compatibility, layout = self.execution._thread_signature(case)
        if owned is None:
            key = digest([None if new_entry else case.ticker, compatibility, layout])
            template, acquired = await self._call(self.registry.template, case.ticker, key, compatibility)
            while template['status'] != 'READY':
                if acquired:
                    try:
                        _, job = await self._phase(case=case, record=template, phase='w3_template',
                            payload={'template_format': layout}, context=None, research=None)
                        await self._call(self.agent.register_template, job.job_id)
                        await self._call(self.registry.ready_template, template['record_id'],
                                         job.thread_id, template['lease_token'])
                        template['thread_id'] = job.thread_id
                        template['status'] = 'READY'
                    except (Exception, asyncio.CancelledError):
                        def failed():
                            with self.journal.transaction() as db:
                                db.execute("UPDATE runtime_v2_w3_threads SET status='FAILED',lease_until=NULL "
                                           "WHERE record_id=? AND lease_token=?",
                                           (template['record_id'], template['lease_token']))
                        await self._call(failed)
                        raise
                else:
                    # Await the existing owner with reads only; neither recursion nor writer polling.
                    await asyncio.sleep(.1)
                    def read_template():
                        with self.journal.transaction(write=False) as db:
                            return dict(db.execute(
                                'SELECT * FROM runtime_v2_w3_threads WHERE record_id=?',
                                (template['record_id'],)).fetchone())
                    template = await self._call(read_template)
                    if template['status'] == 'FAILED' and not template.get('lease_until'):
                        raise W3Error('fast_root_failed', 'Existing Root initialization failed')
                    if template.get('lease_until') and template['lease_until'] <= self.journal.clock().isoformat():
                        template, acquired = await self._call(self.registry.template, case.ticker, key, compatibility)
            owned = await self._call(self.registry.create_case, ticker=case.ticker,
                case_id=case.case_id, compatibility=compatibility, parent_id=template['thread_id'],
                accepted_at=datetime.fromisoformat(stage['accepted_at']), stage_key=phase)
        return await self._call(self.execution._prepared_thread, case, owned, profile, phase)

    async def _branch(self, case, label, state):
        try:
            return await self._attempt(case, label, state, state['stages'].get(TRADE_PHASE + ':' + label))
        except Exception as exc:
            if not retryable_failure(exc) or expired(case, self.journal.clock()):
                raise
            main = await self._call(self.registry.stage, case.case_id, TRADE_PHASE)
            if main['status'] == 'COMMITTED':
                raise
            return await self._attempt(case, label, state)

    async def _attempt(self, case, label, state, saved=None):
        phase = TRADE_PHASE + ':' + label
        branch = branch_case(case, label, getattr(self.agent, '_model_provider', None))
        if saved is None:
            saved = await self._call(self.registry.stage, case.case_id, phase)
        if saved.get('result_json') is not None:
            state['records'][label] = await self._call(self.registry.bound, case.case_id, phase)
            return contract_models(case.w3_contract_version)[0].model_validate(saved['result_json']), SimpleNamespace(
                job_id=saved['worker_job_id'], thread_id=saved['thread_id'])
        if saved['status'] == 'FAILED':
            raise W3Error('fast_branch_failed', saved.get('error') or 'Original branch failed')
        if state.get('already_committed'):
            raise W3Error('fast_already_committed', 'Recovered committed decision')
        if expired(case, self.journal.clock()):
            raise TimeoutError('fast_decision_deadline')
        # B has no internal research dependency. A's context readiness cannot delay B.
        if label == 'B':
            pin = {k: v for k, v in case.version_pin.model_dump().items()
                   if k in W3ContextVersionPin.model_fields}
            context = W3PreparedContext(version_pin=W3ContextVersionPin.model_validate(pin),
                                       document1='Internal Research unavailable for this branch', document2_publication_state='NOT_APPLICABLE', context_cutoffs={'D1': None})
        else:
            context = await self._call(self.agent.prepare_case, branch)
        labels = case_labels(branch, history_matches=[], watch_followup=False, event_keys=[])
        payload = build_case_payload(branch, context, events=[], history=[], labels=labels,
                                     state=state['global'], journal=self.journal)
        record = await self._thread(branch, phase, saved)
        state['records'][label] = record
        return await self._phase(case=branch, record=record, phase=TRADE_PHASE,
                                 payload=payload, context=context, research=None)

    def trade(self, case):
        states = getattr(self.agent, '_fast_races', None)
        if states is None:
            states = self.agent._fast_races = {}
        from .fencing import effect_owner_token
        owner = effect_owner_token()
        state = states.get(case.case_id)
        if state is not None and state.get('owner') != owner:
            # Reattach original paid Jobs through their existing branch records.
            state = None
        if state is None:
            recent = self.journal.get('w3_recent_filled_snapshot', case.case_id)
            if recent is None:
                recent = prepare_recent_trade(self.journal, self.execution.service.repository, case)
            global_state = self.journal.get('w3_global_input', case.case_id)
            now = self.journal.clock()
            if global_state is None:
                with self.journal.transaction(write=False) as db:
                    global_state = global_snapshot(db, case.ticker, now)
            stages, _, frozen = self.registry.register_trade_bundle(case_id=case.case_id, ticker=case.ticker,
                phases=(TRADE_PHASE + ':A', TRADE_PHASE + ':B'), template=None, compatibility='',
                frozen=dict(w3_recent_filled_snapshot=recent, w3_global_input=global_state,
                    w3_time_awareness=dict(case_id=case.case_id, started_at_utc=now.isoformat())),
                accepted_at=now, create_threads=False)
            case.frozen_inputs['w3_time_awareness'] = frozen['w3_time_awareness']
            state = states[case.case_id] = dict(records={}, owner=owner, stages=stages)
            state['global'] = frozen['w3_global_input']
            state['already_committed'] = stages[TRADE_PHASE]['status'] == 'COMMITTED'
        return self._next(case, state)

    def _next(self, case, state):
        async def next_results():
            if 'race' not in state:
                deadline = case.frozen_inputs['fast_lane'].get('deadline_at')
                end = datetime.fromisoformat(deadline) if deadline else None
                state['race'] = TradeRace(
                    {label: partial(self._branch, case, label, state) for label in ('A', 'B')},
                    remaining=(lambda: (end - self.journal.clock()).total_seconds()) if end else None)
            return await state['race'].next_results()
        try:
            results = self.agent._wait_v4(next_results(), key=case.case_id + ':fast-next')
        except W3Error as exc:
            reader = getattr(exc, 'phase_result', None)
            if reader:
                exc.effect_continuation = partial(self._consume, case.case_id, state, reader)
            raise
        return self._consume(case.case_id, state, lambda: results)

    def _consume(self, case_id, state, reader):
        case = self.execution.service.repository.get_case(case_id)
        for label, value in reader():
            phase = TRADE_PHASE + ':' + label
            if isinstance(value, Exception):
                from .journal import LeaseLost, RuntimeStopping
                if isinstance(value, (LeaseLost, RuntimeStopping)):
                    self.agent._fast_races.pop(case_id, None)
                    raise value
                job_id = getattr(value, 'fast_job_id', None)
                def fail_branch():
                    with self.journal.transaction() as db:
                        assert_write_lease(db)
                        db.execute("UPDATE runtime_v2_w3_stages SET status='FAILED',error=? "
                                   "WHERE case_id=? AND phase=? AND result_json IS NULL",
                                   (str(value)[:1000], case_id, phase))
                        if job_id:
                            db.execute("INSERT OR IGNORE INTO runtime_values VALUES('w3_ack_pending',?,'true')", (job_id,))
                            if label == 'B':
                                db.execute("INSERT OR IGNORE INTO runtime_values VALUES('w3_resident_release',?,'true')", (job_id,))
                self.execution._write_result(fail_branch)
                if job_id:
                    self.execution._queue_ack([job_id])
                state['race'].acknowledge(label)
                continue
            result, job = value
            # A non-directional receipt cannot win early. Resolve it once at settlement.
            uncommitted_direction = (
                result.decision in {'LONG', 'SHORT'}
                and self.registry.stage(case_id, TRADE_PHASE)['status'] != 'COMMITTED'
            )
            pending = self.execution._prepare_result(phase, result, job, job.thread_id)
            committed = uncommitted_direction and not expired(case, self.journal.clock())
            if committed:
                pending += self.execution._prepare_result(TRADE_PHASE, result, job, job.thread_id)
                try:
                    self.execution._commit_trade(case, state['records'][label], result, pending=pending)
                except TimeoutError as exc:
                    if str(exc) != 'fast_decision_deadline':
                        raise
                    case = self.execution.service.repository.get_case(case_id)
                    committed = False
                    pending = self.execution._prepare_result(phase, result, job, job.thread_id)
            if not committed:
                def save_branch():
                    with self.journal.transaction() as db:
                        assert_write_lease(db)
                        self.execution._save_pending_results(db, case_id, pending, release_fast_resident=True)
                self.execution._write_result(save_branch)
            if label == 'B' and not committed:
                # DeepSeek has no Operations handoff. Release its completed
                # resident via the existing ACK path without waiting for Sol.
                self.execution._queue_ack([job.job_id])
            state['race'].acknowledge(label)
        if not state['race'].finished or state['race'].completed:
            return self._next(case, state)
        # Both branches are settled. Reuse one short snapshot for selection and ACK.
        stages = self.registry.trade_stages(case_id)
        main = stages[TRADE_PHASE]
        if main['status'] != 'COMMITTED':
            branches = [stages[TRADE_PHASE + ':' + k] for k in ('A', 'B')]
            selected = next((k for k, s in zip(('A', 'B'), branches)
                             if s['result_json'] and s['result_json']['decision'] == 'NO_TRADE'), None)
            if selected is None:
                self.agent._fast_races.pop(case_id, None)
                raise W3Error('fast_no_valid_result', 'Neither branch returned a valid decision')
            saved = stages[TRADE_PHASE + ':' + selected]
            result = contract_models(case.w3_contract_version)[0].model_validate(saved['result_json'])
            job = SimpleNamespace(job_id=saved['worker_job_id'], thread_id=saved['thread_id'])
            record = state['records'].get(selected) or self.registry.bound(case_id, saved['phase'])
            self.execution._commit_trade(case, record, result,
                pending=self.execution._prepare_result(TRADE_PHASE, result, job, job.thread_id))
        sol = state['records'].get('A') or self.registry.bound(case_id, TRADE_PHASE + ':A')
        ack = stages[TRADE_PHASE + ':A'].get('worker_job_id')
        if sol and sol.get('thread_id'):
            effect = RuntimeEffect(case_id=case_id, effect_type=RuntimeSideEffect.W3_POST_DECISION,
                                   idempotency_key=f'{case_id}:W3:{OPERATIONS_PHASE}')
            released = (case.w3_trade_decision or {}).get("decision") in ("LONG", "SHORT")
            with self.journal.transaction(operation="w3.post_decision" if released else "w3.post") as db:
                assert_write_lease(db)
                self.execution._enqueue_in_transaction(db, effect)
                if ack:
                    db.execute("INSERT OR IGNORE INTO runtime_values VALUES('w3_ack_pending',?,?)",
                               (ack, encode({'case_id': case_id})))
        else:
            case.w3_operations_status = 'FAILED'
            case.w3_operations_error = 'Sol branch has no recoverable Thread'
            self.execution.service.repository.save_case(case)
            self.registry.release(case_id)
            if ack:
                self.journal.set('w3_ack_pending', ack, {'case_id': case_id})
        if ack:
            self.execution._queue_ack([ack])
        self.agent._fast_races.pop(case_id, None)
        self.execution.service._wake_effects()
