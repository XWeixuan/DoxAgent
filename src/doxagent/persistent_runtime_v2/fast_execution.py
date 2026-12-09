"""Fast W3 uses the existing Effect owner, phase records, Worker and output commit."""

import asyncio
from datetime import datetime
from functools import partial
from types import SimpleNamespace

from .fast_lane import branch_case
from .fast_race import TradeRace
from .journal import digest
from .schema import RuntimeEffect, RuntimeSideEffect, W3ContextVersionPin
from .w3 import W3Error, W3PreparedContext
from .w3_context import build_case_payload, case_labels, global_snapshot
from .w3_contracts import OPERATIONS_PHASE, TRADE_PHASE, contract_models
from .w3_v6 import freeze_recent_trade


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

    async def _thread(self, case, phase):
        owned = await self._call(self.registry.bound, case.case_id, phase)
        profile, new_entry, compatibility, layout = self.execution._thread_signature(case)
        if owned is None:
            key = digest([None if new_entry else case.ticker, compatibility, layout])
            template, acquired = await self._call(self.registry.template, case.ticker, key, compatibility)
            if template['status'] != 'READY':
                if acquired:
                    try:
                        _, job = await self._phase(case=case, record=template, phase='w3_template',
                            payload={'template_format': layout}, context=None, research=None)
                        await self._call(self.agent.register_template, job.job_id)
                        await self._call(self.registry.ready_template, template['record_id'],
                                         job.thread_id, template['lease_token'])
                        template['thread_id'] = job.thread_id
                        template['status'] = 'READY'
                    except Exception:
                        def failed():
                            with self.journal.transaction() as db:
                                db.execute("UPDATE runtime_v2_w3_threads SET status='FAILED',lease_until=NULL "
                                           "WHERE record_id=? AND lease_token=?",
                                           (template['record_id'], template['lease_token']))
                        await self._call(failed)
                        raise
                else:
                    # A single existing initialization owns this Root. Other branch is independent.
                    await asyncio.sleep(.05)
                    return await self._thread(case, phase)
            if hasattr(self.agent, 'configure_ready'):
                await self._call(self.agent.configure_ready, case, template, active_public=True)
            stage = await self._call(self.registry.stage, case.case_id, phase)
            owned = await self._call(self.registry.create_case, ticker=case.ticker,
                case_id=case.case_id, compatibility=compatibility, parent_id=template['thread_id'],
                accepted_at=datetime.fromisoformat(stage['accepted_at']), stage_key=phase)
        return await self._call(self.execution._prepared_thread, case, owned, profile, phase)

    async def _branch(self, case, label, state):
        phase = TRADE_PHASE + ':' + label
        branch = branch_case(case, label, getattr(self.agent, '_model_provider', None))
        saved = await self._call(self.registry.stage, case.case_id, phase)
        if saved.get('result_json') is not None:
            state['records'][label] = await self._call(self.registry.bound, case.case_id, phase)
            return contract_models(case.w3_contract_version)[0].model_validate(saved['result_json']), SimpleNamespace(
                job_id=saved['worker_job_id'], thread_id=saved['thread_id'])
        if saved['status'] == 'FAILED':
            raise W3Error('fast_branch_failed', saved.get('error') or 'Original branch failed')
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
        record = await self._thread(branch, phase)
        state['records'][label] = record
        return await self._phase(case=branch, record=record, phase=TRADE_PHASE,
                                 payload=payload, context=context, research=None)

    def trade(self, case):
        states = getattr(self.agent, '_fast_races', None)
        if states is None:
            states = self.agent._fast_races = {}
        state = states.get(case.case_id)
        if state is None:
            self.registry.begin_stage(case.case_id, TRADE_PHASE)
            for label in ('A', 'B'):
                self.registry.begin_stage(case.case_id, TRADE_PHASE + ':' + label)
            freeze_recent_trade(self.journal, self.execution.service.repository, case)
            with self.journal.transaction(write=False) as db:
                global_state = global_snapshot(db, case.ticker, self.journal.clock())
            state = states[case.case_id] = dict(records={})
            state['global'] = global_state
        return self._next(case, state)

    def _next(self, case, state):
        async def next_results():
            if 'race' not in state:
                state['race'] = TradeRace({label: partial(self._branch, case, label, state)
                                          for label in ('A', 'B')})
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
                def fail_branch():
                    with self.journal.transaction() as db:
                        db.execute("UPDATE runtime_v2_w3_stages SET status='FAILED',error=? "
                                   "WHERE case_id=? AND phase=? AND result_json IS NULL",
                                   (str(value)[:1000], case_id, phase))
                self.execution._write_result(fail_branch)
                continue
            result, job = value
            main = self.registry.stage(case_id, TRADE_PHASE)
            pending = self.execution._prepare_result(phase, result, job, job.thread_id)
            if main['status'] != 'COMMITTED' and result.decision in {'LONG', 'SHORT'}:
                pending += self.execution._prepare_result(TRADE_PHASE, result, job, job.thread_id)
                self.execution._commit_trade(case, state['records'][label], result, pending=pending)
            else:
                self.execution._write_result(lambda: self.registry.save_result(
                    case_id, phase, result, thread_id=job.thread_id, worker_job_id=job.job_id))
        if not state['race'].finished or state['race'].completed:
            return self._next(case, state)
        main = self.registry.stage(case_id, TRADE_PHASE)
        if main['status'] != 'COMMITTED':
            branches = [self.registry.stage(case_id, TRADE_PHASE + ':' + k) for k in ('A', 'B')]
            selected = next((k for k, s in zip(('A', 'B'), branches) if s['result_json']), None)
            if selected is None:
                self.agent._fast_races.pop(case_id, None)
                raise W3Error('fast_no_valid_result', 'Neither branch returned a valid decision')
            saved = self.registry.stage(case_id, TRADE_PHASE + ':' + selected)
            result = contract_models(case.w3_contract_version)[0].model_validate(saved['result_json'])
            job = SimpleNamespace(job_id=saved['worker_job_id'], thread_id=saved['thread_id'])
            self.execution._commit_trade(case, state['records'][selected], result,
                pending=self.execution._prepare_result(TRADE_PHASE, result, job, job.thread_id))
        if state['records'].get('A'):
            effect = RuntimeEffect(case_id=case_id, effect_type=RuntimeSideEffect.W3_POST_DECISION,
                                   idempotency_key=f'{case_id}:W3:{OPERATIONS_PHASE}')
            with self.journal.transaction() as db:
                self.execution._enqueue_in_transaction(db, effect)
        else:
            case.w3_operations_status = 'FAILED'
            case.w3_operations_error = 'Sol branch has no recoverable Thread'
            self.execution.service.repository.save_case(case)
        for label in ('A', 'B'):
            stage = self.registry.stage(case_id, TRADE_PHASE + ':' + label)
            if stage.get('worker_job_id'):
                if label == 'B':
                    self.journal.set('w3_resident_release', stage['worker_job_id'], True)
                self.journal.set('w3_ack_pending', stage['worker_job_id'], {'case_id': case_id})
                self.execution._queue_ack([stage['worker_job_id']])
        self.agent._fast_races.pop(case_id, None)
        self.execution.service._wake_effects()
