"""A physical acquisition never waits for admission, BODY, distribution or Read."""

from __future__ import annotations

import asyncio
import logging
import time
import copy
from collections import defaultdict
from datetime import datetime, timedelta
from types import SimpleNamespace

from ..admission import AdmissionContext
from ..collection_override import CollectionStopped, REQUEST_GATE
from ..poll_trace import REQUESTS, DEMAND
from ..schema import (
    AcquisitionMode,
    PollContext,
    SharedPollContext,
    PollResult,
    PollState,
    canonical_json,
    sha256_text,
    new_id,
    utc_now,
)
from ..scheduler import GlobalPollScheduler
from ..search_plan import build_query_plan
from ..storage_lane import StorageLane, WRITE_TIMINGS, acceptance_active
from ..yahoo_sources import yahoo_lane
from ..polling_cadence import unit_interval
from .config import Configuration, ConfigurationLoader, load
from .store import AcquisitionStore, path_for, required_unit

log = logging.getLogger(__name__)


def recovery_checkpoint(previous, proposed):
    """Old adapter bridge: carry recovery scalars, never uncommitted page cursors."""
    recovery={'failures','consecutive_failures','retry_at','retry_not_before','next_eligible',
        'error','last_error','last_error_code','last_error_message','recovery_token','status',
        'last_attempt_at','next_due_at','next_dispatch_at'}
    result=dict(previous)
    for key,value in proposed.items():
        if key in recovery:result[key]=value
        elif isinstance(value,dict):result[key]=recovery_checkpoint(previous.get(key,{}) if isinstance(previous.get(key),dict) else {},value)
    return result


def balanced_phases(desired):
    """Spread current physical HEAD work; transient tails never reshuffle it."""
    groups = defaultdict(list)
    for key, (source, targets, unit, options) in desired.items():
        if unit.startswith('TAIL:'):
            continue
        period = options['ir_spec'].target_interval_seconds if 'ir_spec' in options else min(b.polling.target_interval_seconds for b in targets)
        period = unit_interval(source, unit, period)
        route = yahoo_lane(unit) if source.source_id == 'yahoo_finance_news' else 'all'
        groups[(source.source_id, period, route)].append(key)
    phases = {}
    for group, members in groups.items():
        members.sort(key=lambda key: sha256_text(':'.join(key)))
        spacing = group[1] / len(members)
        offset = int(sha256_text(canonical_json(group))[:8], 16) / 2**32 * spacing
        signature = sha256_text(canonical_json([group, members]))
        for rank, key in enumerate(members):
            phases[key] = (offset + rank * spacing, signature)
    return phases


class SnapshotGate:
    def __init__(self, owner, source, bindings):
        self.owner, self.source, self.bindings = owner, source, bindings

    def check(self):
        config = self.owner.config
        source = config.sources.get(self.source.source_id)
        control=getattr(self.owner,'_control',None)
        if not source or not source.enabled or (control and not control['sources'].get(source.source_id,(0,False))[1]):
            raise CollectionStopped('COLLECTION_SOURCE_DISABLED')
        if source.version!=self.source.version or (control and control['sources'].get(source.source_id,(0,False))[0]!=source.version):
            raise CollectionStopped('COLLECTION_SOURCE_CONFIGURATION_CHANGED')
        now=utc_now()
        for binding in self.bindings:
            if config.allowed(binding,now,control=control):continue
            current=config.bindings.get(binding.binding_id)
            if not current or not current.enabled or (control and not control['bindings'].get(binding.binding_id,(0,False))[1]):
                reason='COLLECTION_BINDING_DISABLED'
            elif current.version!=binding.version or (control and control['bindings'].get(binding.binding_id,(0,False))[0]!=binding.version):
                reason='COLLECTION_BINDING_CONFIGURATION_CHANGED'
            elif (control['pauses'] if control else config.pauses).get(binding.ticker)=='all':
                reason='COLLECTION_TICKER_PAUSED'
            elif control and binding.ticker not in control['running']:
                reason='COLLECTION_TICKER_STOPPED'
            else:
                override=control['override'] if control else config.override
                reason='COLLECTION_OVERRIDE_EXPIRED' if override.get('enabled') and override.get('expires_at') and now>=datetime.fromisoformat(override['expires_at']) else 'COLLECTION_CALENDAR_OR_SCHEDULE_CLOSED'
            raise CollectionStopped(reason)


class Collector:
    def __init__(self, settings, adapters, *, store=None, config_loader=load):
        self.settings, self.adapters = settings, adapters
        self._storage = StorageLane(log_slow=False)
        self._capture_samples = []
        self._capture_logged = self._capture_dropped = 0
        self._capture_noop = 0
        self._capture_noop_max_ms = 0.0
        self._capture_summary_at = time.monotonic()
        self._owns_store = store is None
        self.store = store or AcquisitionStore(path_for(settings.message_bus_v2_sqlite_path), keep_wal=True)
        self.config_loader = ConfigurationLoader() if config_loader is load else config_loader
        from concurrent.futures import ThreadPoolExecutor
        self._configuration_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix='collector-config')
        self.config = Configuration()
        self.inflight = {}
        self.states = {}
        self.desired = {}
        self._stop = False
        self._control = None
        self._plan_dirty = False
        # Reuse the tested unit definitions and actual-request limiter without
        # constructing its business Repository, intake worker or orchestration.
        self.planner = object.__new__(GlobalPollScheduler)
        p = self.planner
        p._clock, p._sleep = time.monotonic, asyncio.sleep
        p._limiters, p._query_plans, p._group_demand, p._source_demand = {}, {}, {}, {}
        p._group_state_cache, p._request_starts = {}, {}
        p._wake = asyncio.Event()
        p._intake_backlogged = False
        p.repository = SimpleNamespace(list_sources=lambda: list(self.config.sources.values()))

    async def persist(self, operation, *args, _lane_priority=1, _capture_started=None, **kwargs):
        # One existing writer executor, independent of DNS/HTTP/parser work.
        name = getattr(operation, '__name__', '')
        if name not in {'capture_page', 'capture_stream'} or not acceptance_active():
            return await self._storage.call(operation, *args, _lane_priority=_lane_priority, **kwargs)
        if name == 'capture_page' and not args[3]['result']['messages']:
            return await self._storage.call(operation, *args, _lane_priority=_lane_priority, **kwargs)
        queued = time.monotonic()
        sample = {'source': args[0].source_id}
        def measured():
            started = time.monotonic()
            admitted = WRITE_TIMINGS.get()['admitted_at']
            sample.update(queue_ms=(admitted-queued)*1000, executor_ms=(started-admitted)*1000)
            try:
                return operation(*args, _timings=sample, **kwargs)
            finally:
                sample['work_ms'] = (time.monotonic()-started)*1000
        try:
            return await self._storage.call(measured, _lane_priority=_lane_priority)
        except BaseException as exc:
            sample['error'] = type(exc).__name__
            raise
        finally:
            sample.update(page_ms=(time.monotonic()-(_capture_started or queued))*1000,
                          durable_return_at=utc_now().isoformat())
            if sample.get('capture_id') or sample.get('error'):
                if len(self._capture_samples) < 2048:
                    self._capture_samples.append(sample)
                else:
                    self._capture_dropped += 1
                if sample['page_ms'] >= 500 and self._capture_logged < 64:
                    self._capture_logged += 1
                    log.warning('collector_capture_slow %s', canonical_json(sample))
            else:
                self._capture_noop += 1
                self._capture_noop_max_ms = max(self._capture_noop_max_ms, sample['page_ms'])

    def _capture_summary(self, *, force=False):
        if not self._capture_samples or (not force and acceptance_active()
                and time.monotonic()-self._capture_summary_at < 60):
            return
        groups = defaultdict(list)
        def percentile(values, q):
            position = (len(values)-1)*q
            left = int(position)
            return round(values[left]+(values[min(left+1,len(values)-1)]-values[left])*(position-left),3)
        for sample in self._capture_samples:
            groups[sample['source']].append(sample)
        sources = {}
        for source, samples in groups.items():
            created = [s for s in samples if s.get('capture_id') and not s.get('error')]
            result = {'attempts':len(samples),'created':len(created),
                      'errors':sum(bool(s.get('error')) for s in samples)}
            for key in ('page_ms','queue_ms','executor_ms','lock_ms','prepare_ms','begin_ms','commit_ms','work_ms'):
                values = sorted(s[key] for s in created if key in s)
                if values:
                    result[key] = {'n':len(values), **{label:percentile(values,q)
                                     for label,q in [('p50',.5),('p95',.95),('p99',.99),('max',1)]}}
            sources[source] = result
        log.warning('collector_capture_summary %s', canonical_json({'sources':sources,'dropped':self._capture_dropped,
                    'noop':self._capture_noop,'noop_max_ms':round(self._capture_noop_max_ms,3)}))
        self._capture_summary_at = time.monotonic()
        if not acceptance_active():
            self._capture_samples.clear()

    async def refresh(self, *, seeds=False):
        from functools import partial
        try:
            config = await asyncio.get_running_loop().run_in_executor(
                self._configuration_reader, partial(self.config_loader, self.settings, seeds=seeds))
        finally:
            if isinstance(self.config_loader, ConfigurationLoader):
                self._control = self.config_loader.current_control
        scope=tuple(b.binding_id for b in config.bindings.values() if config.allowed(b,utc_now()))
        if (isinstance(self.config_loader,ConfigurationLoader) and config is self.config
                and not seeds and not self._plan_dirty and scope==getattr(self,"_active_config_scope",None)):
            return
        self._plan_dirty = False
        self._active_config_scope=scope
        self.config = config
        if seeds:
            self.states = await self.persist(self.store.states)
        p = self.planner
        streaming = getattr(self.adapters, "set_streaming_bindings", None)
        if streaming is not None:
            streaming(
                {
                    b.binding_id
                    for b in config.bindings.values()
                    if b.source_id == "ibkr_news" and config.allowed(b, utc_now())
                }
            )
        p._configured_sources = [s for s in config.sources.values() if s.enabled]
        p._query_plans = {}
        for b in config.bindings.values():
            s = config.sources.get(b.source_id)
            terms = config.terms.get(b.ticker)
            if s and terms and s.acquisition_mode is AcquisitionMode.BY_SEARCH:
                try:
                    p._query_plans[(s.source_id, b.ticker)] = build_query_plan(
                        s, terms[1], terms[0]
                    ).model_dump(mode="json")
                except ValueError:
                    log.warning(
                        "collector incomplete query source=%s ticker=%s", s.source_id, b.ticker
                    )
        desired = {}
        now = utc_now()
        records_by_binding = defaultdict(list)
        for key, record in self.states.items():
            records_by_binding[key[0]].append((key, record))
        for b in config.bindings.values():
            s = config.sources.get(b.source_id)
            if not s or not b.enabled or not b.polling.enabled or not config.allowed(b, now):
                continue
            if not b.polling.active_at(now):
                continue
            if s.source_id in {"x_official_posts", "ibkr_broadtape_press", "synoptic_prnewswire"}:
                continue  # Dedicated shared long connection, never a polling work unit.
            if s.source_id == "corporate_ir_press_releases":
                from ..corporate_ir.schema import endpoints

                units = [
                    ("IR:" + spec.endpoint_id, {"ir_spec": spec,
                        "request_multiplier": 2 if spec.parser_parameters.get("http_rss_race") else 1})
                    for spec in endpoints(s, b)
                    if spec.enabled
                ]
                for spec in endpoints(s, b):
                    head = self.states.get((b.binding_id, "IR:" + spec.endpoint_id), {}).get(
                        "state", {}
                    )
                    if spec.enabled and head.get("checkpoint", {}).get("ir_state", {}).get(
                        "checkpoint", {}
                    ).get("recovery_url"):
                        units.append(
                            ("TAIL:IR:" + spec.endpoint_id, {"ir_spec": spec, "recovery": True, "coverage_required": True})
                        )
            else:
                state = self.binding_state(b, _records=records_by_binding[b.binding_id])
                units = [
                    (o["acquisition_unit"], o)
                    for _, o in p.work_units(s, b, state, now, include_all=True)
                ]
            for unit, options in units:
                options={**options,'coverage_required':required_unit(s.source_id,unit)}
                # These public feed URLs contain no ticker query. Keep logical
                # subscriptions/admission, but fetch each public endpoint once.
                shared = s.acquisition_mode.shared_distribution or (
                    s.source_id in {'nist_news', 'ferc_news', 'ema_chmp_highlights'} and unit.startswith('FEED:'))
                key = (s.source_id if shared else b.binding_id, unit)
                if key not in desired:
                    desired[key] = [s, [], unit, options]
                desired[key][1].append(b)
        # Merge only this provider's native batch requests, before dispatch.
        # Each binding keeps HEAD/state; membership is part of its generation.
        benzinga = defaultdict(list)
        for key, (s, targets, unit, options) in list(desired.items()):
            if s.source_id == 'benzinga_news' and unit == 'HEAD':
                for target in targets:
                    benzinga[canonical_json([target.source_parameters, target.polling.model_dump(mode='json')])].append((target,s,options))
                del desired[key]
        for members in benzinga.values():
            members.sort(key=lambda x:x[0].ticker)
            for offset in range(0,len(members),5):
                batch=members[offset:offset+5]
                targets=[x[0] for x in batch]
                from ..benzinga_batch import common_branch_frontiers
                frontiers=common_branch_frontiers([self.states.get((b.binding_id,'HEAD'),{}).get('state',{}) for b in targets])
                fingerprint=sha256_text(canonical_json([(b.binding_id,b.source_parameters) for b in targets]))
                desired[('benzinga:'+fingerprint,'HEAD')]=[batch[0][1],targets,'HEAD',
                    {**batch[0][2],'benzinga_tickers':[b.ticker for b in targets],'benzinga_branch_since':frontiers,'request_multiplier':2}]
        barrons=sorted((key for key,value in desired.items() if value[0].source_id=='barrons_ticker_news'),
                       key=lambda key:desired[key][1][0].ticker)
        from ..barrons_listing import ordered_routes
        for key in barrons:
            s,targets,unit,options=desired[key]
            routes=s.default_parameters.get('http_exit_routes',['jp-standard-6','sg-standard-1'])
            candidates=ordered_routes(targets[0].ticker, routes)
            options['query_plan_override']={'barrons_route':candidates[0], 'barrons_routes':candidates}
            options['request_multiplier']=3
        phases = balanced_phases(desired)
        # Demand is physical endpoints/queries/channels, never a fixed ticker count.
        rates = defaultdict(float)
        groups = defaultdict(float)
        limiter_rates=defaultdict(float)
        for key, (s, targets, unit, options) in desired.items():
            if s.acquisition_mode.shared_distribution:
                options['roster']=sha256_text(canonical_json(sorted(b.binding_id for b in targets)))
                prior=next((self.states[(b.binding_id,unit)]['state'] for b in targets
                    if (b.binding_id,unit) in self.states), {})
                options['force_refresh']=prior.get('association_roster')!=options['roster']
            period = (
                options["ir_spec"].target_interval_seconds
                if "ir_spec" in options
                else min(b.polling.target_interval_seconds for b in targets)
            )
            period = unit_interval(s, unit, period)
            if options.get('coverage_required', not unit.startswith("TAIL:")):
                demand = options.get("request_multiplier", 1) / period
                rates[s.source_id] += demand
                groups[s.scheduler_group] += demand
                limiter_key=s.source_id
                if s.source_id=="yahoo_finance_news":
                    limiter_key+=':'+yahoo_lane(unit)
                limiter_rates[limiter_key]+=demand
            phase, phase_key = phases.get(key, ((int(sha256_text(':'.join(key))[:8], 16) % max(1, period * 1000)) / 1000, None))
            options['schedule_phase_key'] = phase_key
            generation = self.generation(s, targets, options)
            for b in targets:
                state = self.states.get((b.binding_id, unit))
                required=options.get('coverage_required',not unit.startswith('TAIL:'))
                if state and state.get('required',0)>=0 and bool(state['required'])!=required:
                    state['required']=required
                if (state and state["generation"] == generation and state.get("required", 0) >= 0
                    and state["state"].get("schedule_interval_seconds")==period
                    and state["state"].get("schedule_phase_version") == 3
                    and state["state"].get("schedule_phase_key") == phase_key):
                    continue
                seed = config.seeds.get(b.binding_id)
                old = (
                    dict(state["state"])
                    if state
                    else (seed.model_dump(mode="json") if seed else {})
                )
                if not state:
                    old.update((seed.units.get(unit, {}) if seed else {}))
                    if s.acquisition_mode.shared_distribution and prior:
                        for field in ('checkpoint','association_roster'):
                            if field in prior:
                                old[field] = copy.deepcopy(prior[field])
                    if s.source_id == 'yahoo_finance_news' and unit == 'GRAPHQL_HEAD':
                        # Adding a parallel path to an already running ticker is
                        # not a new ticker bootstrap. Exact freshness still gates intake.
                        old['bootstrap_complete'] = any(
                            self.states.get((b.binding_id, head), {}).get('state', {}).get('bootstrap_complete', False)
                            for head in ('HEAD', 'SUPPLEMENT_HEAD')
                        ) or bool(old.get('bootstrap_complete'))
                old.pop("units", None)
                old.pop("projection_counts", None)
                if "ir_spec" in options:
                    ir = config.ir_seeds.get((b.binding_id, options["ir_spec"].endpoint_id))
                    if ir and not old.get("checkpoint", {}).get("ir_state"):
                        old.update(
                            checkpoint={"ir_state": ir.model_dump(mode="json")},
                            bootstrap_complete=ir.bootstrap_complete,
                        )
                epoch = now + timedelta(
                    seconds=phase
                )
                old.update(
                    coverage_group=options.get('coverage_group'),
                    schedule_phase_version=3,
                    schedule_phase_key=phase_key,
                    target_due_at=epoch.isoformat(),
                    next_dispatch_at=epoch.isoformat(),
                    schedule_interval_seconds=period,
                )
                if 'ir_spec' in options:
                    old['_ir_endpoint'] = options['ir_spec'].model_dump(mode='json')
                state = {
                    "state": old,
                    "generation": generation,
                    "input_key": None,
                    "required": options.get('coverage_required', not unit.startswith("TAIL:")),
                }
                self.states[(b.binding_id, unit)] = state
            await self.persist(self.store.configure_work, s, targets, unit, generation,
                                    self.states, physical_key=key)
        # Reconcile persisted units too: after restart self.desired is empty,
        # while old query hashes can still be marked required in the owner DB.
        expected = {(b.binding_id, unit) for _, targets, unit, _ in desired.values() for b in targets}
        for (binding_id, unit), record in self.states.items():
            if record.get('required', 0) >= 0 and (binding_id, unit) not in expected:
                await self.persist(self.store.disable_unit, binding_id, unit, at=now)
                record['required'] = -1
        self.desired = desired
        p._source_demand, p._group_demand = dict(rates), dict(groups)
        p._limiter_demand=dict(limiter_rates)
        await self.persist(
            self.store.meta,
            "configuration",
            {
                "at": config.at,
                "override_revision": (self._control['override'] if self._control else config.override).get("revision", 0),
                "units": len(desired),
                "physical_demand": dict(rates),
            },
        )

    @staticmethod
    def generation(source, targets, options):
        return sha256_text(
            canonical_json(
                [
                    source.adapter_ref,
                    source.version,
                    sorted((b.binding_id,b.version) for b in targets),
                    options.get('schedule_phase_key'),
                    source.default_parameters,
                    None if source.acquisition_mode.shared_distribution
                    else targets[0].source_parameters,
                    options.get("query_plan_override"),
                    options["ir_spec"].fingerprint if "ir_spec" in options else None,
                ] + ([options['benzinga_tickers']] if options.get('benzinga_tickers') else [])
            )
        )

    def binding_state(self, binding, *, _records=None):
        seed = self.config.seeds.get(binding.binding_id)
        state = seed or PollState(
            binding_id=binding.binding_id, source_id=binding.source_id, ticker=binding.ticker
        )
        units = {
            # Admission deferral is current Work health, not a legacy poll
            # result. Preserve its due time/cursor without feeding an unknown
            # enum into the shared scheduler's planning-only PollState.
            u: {k: v for k, v in r["state"].items() if k in PollState.model_fields
                and not (k == "status" and v == "deferred")}
            for (bid, u), r in (self.states.items() if _records is None else _records)
            if bid == binding.binding_id and (
                r.get("required", 0) >= 0
                # Retired completion is still planning evidence for this head.
                # Dropping it resurrects the same finished Reuters tail every
                # configuration refresh; it does not make the tail executable.
                or (binding.source_id == "reuters_site_search" and u.startswith("TAIL:")
                    and self.states.get((bid, "QUERY:" + u[5:]), {}).get("required", -1) >= 0
                    and r["state"].get("checkpoint", {}).get("queries", {}).get(u[5:], {}).get("done"))
                or (binding.source_id == 'calcalist_search' and u.startswith('TAIL:')
                    and self.states.get((bid,'QUERY:'+u[5:]),{}).get('required',-1)>=0
                    and r['state'].get('checkpoint',{}).get('endpoints')
                    and all(not e.get('tail_pending') for e in r['state']['checkpoint']['endpoints'].values()))
            )
        }
        return state.model_copy(update={"units": units})

    async def _refresh_loop(self):
        while not self._stop:
            self._capture_summary()
            try:
                await self.refresh()
            except Exception:
                log.exception(
                    "collector configuration refresh failed; retaining last verified snapshot"
                )
            await asyncio.sleep(1)

    async def _maintenance_loop(self):
        # Keep bounded housekeeping out of the pool serving parsers/commits.
        from concurrent.futures import ThreadPoolExecutor
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='acquisition-retirement')
        try:
            while not self._stop:
                await asyncio.sleep(30)
                try:
                    await StorageLane._execute(self.store.maintain, (), {}, executor=executor)
                except Exception:
                    log.exception("acquisition retirement deferred")
        finally:
            executor.shutdown(wait=True, cancel_futures=True)

    async def run(self, stop):
        await self.persist(self.store.recover_previous_owner)
        await self.refresh(seeds=True)
        refresh = asyncio.create_task(self._refresh_loop())
        maintenance = asyncio.create_task(self._maintenance_loop())
        from ..x_official import OfficialStream
        stream = asyncio.create_task(OfficialStream(self).run(stop))
        from ..press_streams import BroadTapeStream, SynopticStream
        press_streams = [asyncio.create_task(cls(self).run(stop)) for cls in (BroadTapeStream, SynopticStream)]

        try:
            while not stop.is_set():
                now = utc_now()
                for key, task in list(self.inflight.items()):
                    if task.done():
                        if not task.cancelled() and task.exception():
                            log.error(
                                "collector unit failed unit=%s error=%s",
                                key,
                                str(task.exception()),
                            )
                        del self.inflight[key]
                for key, (s, targets, unit, options) in sorted(self.desired.items(), key=lambda item: item[1][0].source_id != "corporate_ir_press_releases"):
                    if key in self.inflight:
                        continue
                    state = self.states[(targets[0].binding_id, unit)]["state"]
                    due = datetime.fromisoformat(state["next_dispatch_at"])
                    if due <= now:
                        if unit.startswith("TAIL:"):
                            from ..pressure import background_allowed

                            if not background_allowed():
                                continue
                        self.inflight[key] = asyncio.create_task(
                            self.acquire(s, targets, unit, options)
                        )
                try:
                    await asyncio.wait_for(stop.wait(), 0.1)
                except TimeoutError:
                    pass
        finally:
            self._stop = True
            refresh.cancel()
            maintenance.cancel()
            stream.cancel()
            for task in press_streams:
                task.cancel()
            for t in self.inflight.values():
                t.cancel()
            await asyncio.gather(refresh, maintenance, stream, *press_streams, *self.inflight.values(), return_exceptions=True)
            if isinstance(self.config_loader, ConfigurationLoader):
                await asyncio.get_running_loop().run_in_executor(self._configuration_reader, self.config_loader.close)
            self._configuration_reader.shutdown(wait=True)
            # Adapter callbacks may outlive their polling task. Drain them before
            # retiring the store executor and its durable connection.
            ibkr = getattr(self.adapters, '_builtins', {}).get('ibkr_news')
            if ibkr is not None:
                await ibkr.close()
            await self._storage.close()
            self._capture_summary(force=True)
            if self._owns_store:
                self.store.close()

    async def acquire(self, source, targets, unit, options):
        from doxagent.site_strategy.scope import AccessRoutingContext, access_routing
        from doxagent.site_strategy.client import ACCESS_RESULTS

        events = []
        from ..scheduler import POLL_TIMINGS
        http_timings = {}
        timing_token = POLL_TIMINGS.set(http_timings)
        from ..publisher_http import HTTP_PHASE
        http_phase = {}
        phase_token = HTTP_PHASE.set(http_phase)
        trace = REQUESTS.set(events)
        access = ACCESS_RESULTS.set([])
        gate = REQUEST_GATE.set(SnapshotGate(self, source, targets))
        demand = DEMAND.set(
            {
                "rate": self.planner._limiter_demand.get(source.source_id+(
                    ':'+yahoo_lane(unit)) if source.source_id=='yahoo_finance_news'
                    else source.source_id,0),
                "work_class": "backfill" if unit.startswith("TAIL:") else "foreground",
            }
        )
        now = utc_now()
        started = time.monotonic()
        b = targets[0]
        row = self.states[(b.binding_id, unit)]
        old = dict(row["state"])
        generation = row["generation"]
        period = old["schedule_interval_seconds"]
        epoch = datetime.fromisoformat(old["target_due_at"])
        due = epoch + timedelta(
            seconds=max(0, int((now - epoch).total_seconds() // period)) * period
        )
        DEMAND.get()["due_at"] = due.isoformat()
        DEMAND.get()["interval_seconds"] = period
        run_id = new_id("collect")
        pending_pages = []
        poll_task = asyncio.current_task()
        page_committed = False
        page_event_offset=0
        committed_checkpoint=options.get('checkpoint',old.get('checkpoint',{}))
        seen = set()
        reason = None
        valid = False
        self.store.start(source, targets, unit, run_id, due, now, period)
        state = dict(old)
        checkpoint = copy.deepcopy(options.get("checkpoint", old.get("checkpoint", {})))

        async def on_page(messages, *, checkpoint=None, observed_at=None, **evidence):
            nonlocal page_committed,page_event_offset,committed_checkpoint
            page_started = time.monotonic()
            pages = []  # Independent SDK callbacks must never replay each other's payloads.
            from ..poll_trace import validate_listing
            listings = validate_listing(events,evidence.get('validated_request_ids'),
                since=0 if evidence.get('validated_request_ids') is not None else page_event_offset)
            page_event_offset=len(events)
            observed = (
                max(e["response_received_at"] for e in listings)
                if listings
                else observed_at.isoformat()
                if observed_at
                else utc_now().isoformat()
            )
            if source.source_id in {'sec_edgar','sec_latest_filings'} and listings:
                request=listings[-1]
                fields=('request_started_at','response_received_at','sec_get_started_at',
                        'sec_rate_granted_at','sec_rate_wait_ms','sec_slot_wait_ms','validators')
                proof={key:request[key] for key in fields if key in request}
                proof.update(poll_started_at=now.isoformat(),source_wait_ms=http_timings.get('source_wait_ms',0))
                messages=[m.model_copy(update={'metadata':{**m.metadata,'sec_listing_timing':proof}}) for m in messages]
            if any(m.publication_time_basis == 'UNKNOWN_FIRST_SEEN' for m in messages):
                messages = await self.persist(
                    self.store.normalize_unknown, source.source_id, messages, observed,
                    _lane_priority=0,
                )
            self.add_payload(
                pages,
                source,
                targets,
                unit,
                messages,
                observed,
                run_id,
                bool(not old.get("bootstrap_complete")),
            )
            for index, (payload, input_key, captured_at) in enumerate(pages):
                payload["generation"] = generation
                try:
                    await self.persist(
                        self.store.capture_page, source, targets, unit, payload,
                        input_key, captured_at, run_id, events,
                        checkpoint=checkpoint if index == len(pages)-1 else None,
                        generation=generation, _lane_priority=0, _capture_started=page_started,
                    )
                except BaseException:
                    # The polling task's finally retains its existing durable
                    # fallback. SDK callbacks instead retain their unacked row.
                    if asyncio.current_task() is poll_task:
                        pending_pages.extend(pages[index:])
                    raise
                page_committed = True
            if checkpoint is not None:
                if not pages:
                    await self.persist(self.store.capture_page, source, targets, unit,
                        {'result': {'messages': []}, 'generation': generation}, None, observed,
                        run_id, events, checkpoint=checkpoint, generation=generation,
                        _lane_priority=0)
                committed_checkpoint=copy.deepcopy(checkpoint)
                state['checkpoint']=committed_checkpoint
            seen.update((m.external_id, m.url) for m in messages)

        try:
            with access_routing(AccessRoutingContext("source:" + source.source_id)):
                async with asyncio.timeout(45 if not unit.startswith("TAIL:") else 30):
                    SnapshotGate(self, source, targets).check()
                    adapter = self.adapters.resolve(
                        source.adapter_ref, source_version=source.version
                    )
                    if "ir_spec" in options:
                        route = options['ir_spec'].parser_parameters.get('http_route') or 'direct'
                        if (old.get('ir_retry_route') and old['ir_retry_route'] != route
                                and old.get('ir_http_status') in {403, 404} and not old.get('ir_provider_retry')):
                            state['retry_not_before'] = None
                            state['ir_consecutive_failures'] = 0
                        if options.get("recovery"):
                            checkpoint = self.states[
                                (b.binding_id, "IR:" + options["ir_spec"].endpoint_id)
                            ]["state"].get("checkpoint", {})
                        retry = state.get('retry_not_before')
                        if retry and datetime.fromisoformat(retry) > now and not options.get('recovery'):
                            result = PollResult(site_access_deferred=True,
                                site_access_deferred_reason=old.get('last_error_code') or 'IR_PROVIDER_BACKOFF',
                                site_access_retry_not_before=datetime.fromisoformat(retry),
                                next_checkpoint=checkpoint, window_done=False)
                        elif options["ir_spec"].parser_parameters.get("http_rss_race") and not options.get("recovery"):
                            from ..rss_http_race import poll_ir
                            result = await poll_ir(self, adapter, options["ir_spec"], PollContext(
                                poll_run_id=run_id, ticker=b.ticker, source=source, binding=b,
                                acquisition_unit=unit, checkpoint=checkpoint, requested_at=now,
                                request_permit=self.planner._limiter(source, unit).permit, on_page=on_page))
                        else:
                            result = await self.ir(
                                adapter, options["ir_spec"], b, checkpoint,
                                recovery=options.get("recovery", False))
                    elif source.acquisition_mode.shared_distribution:
                        result = await adapter.poll_shared(
                            SharedPollContext(
                                run_id=run_id,
                                source=source,
                                acquisition_unit=unit,
                                checkpoint=checkpoint,
                                force_refresh=bool(options.get('force_refresh')),
                                bindings=[self.config.bindings.get(t.ticker+':sec_edgar',t) for t in targets]
                                    if source.source_id=='sec_latest_filings' else [],
                                requested_at=now,
                                request_permit=self.planner._limiter(source, unit).permit,
                                on_page=on_page,
                            )
                        )
                    else:
                        plan = options.get("query_plan_override") or self.planner._query_plans.get(
                            (source.source_id, b.ticker)
                        )
                        if options.get('benzinga_tickers'):
                            plan={**(plan or {}),'benzinga_tickers':options['benzinga_tickers'], 'benzinga_branch_since':options.get('benzinga_branch_since',{})}
                        result = await adapter.poll(
                            PollContext(
                                poll_run_id=run_id,
                                ticker=b.ticker,
                                source=source,
                                binding=b,
                                acquisition_unit=unit,
                                checkpoint=checkpoint,
                                query_plan=plan,
                                is_bootstrap=not old.get("bootstrap_complete", False),
                                requested_at=now,
                                request_permit=self.planner._limiter(source, unit).permit,
                                on_page=on_page,
                            )
                        )
                    valid = (
                        not result.failures
                        and not result.site_access_deferred
                        and result.acquisition_metadata.get("query_attempt_count") != 0
                    )
                    reason = result.site_access_deferred_reason or (
                        result.failures[0].error_code if result.failures else None
                    )
                    state["last_error_message"] = (
                        result.failures[0].error_message if result.failures else None
                    )
                    if 'ir_spec' in options and result.site_access_deferred:
                        state['last_error_message'] = old.get('last_error_message') or reason
                    if 'ir_spec' in options and result.acquisition_metadata.get('ir_provider_retry'):
                        state['ir_provider_retry'] = True
                    state['window_coverage'] = result.window_coverage
                    if result.acquisition_metadata.get('discovery_method') == 'rss_fallback':
                        state['rss_fallback_available'] = any(
                            e.get('role') == 'rss_fallback' and e.get('list_validated') for e in events)
                    if source.source_id == 'nrc_event_notifications':
                        state['parser_rejections'] = result.acquisition_metadata.get('nrc_rejected_events', [])
                    if source.source_id == 'barrons_ticker_news':
                        state['barrons_observation']=result.acquisition_metadata.get('barrons_observation',{})
                    if source.source_id == 'ibkr_news':
                        state['ibkr_observation']={k:result.acquisition_metadata.get(k) for k in
                            ['sdk_admission_wait_ms','pending_count','transport','errors']}
                    if "race" in result.acquisition_metadata:
                        state["race_observation"] = result.acquisition_metadata["race"]
                    if source.acquisition_mode == AcquisitionMode.MASSIVE_DISTRIBUTION:
                        state['wire_observation']=result.acquisition_metadata
                    # A failed response still carries recovery progress. Adapters
                    # advance a page cursor only after their page callback commits.
                    # Never discard failure counts/Retry-After for an empty list.
                    # Successful cursors belong to persisted pages. Failure-only
                    # recovery fields may advance without a successful cursor.
                    if not valid:
                        state['checkpoint']=recovery_checkpoint(committed_checkpoint,
                            result.recovery_delta or result.next_checkpoint)
                    if valid or page_committed:
                        state["bootstrap_complete"] = True
                    remaining = [m for m in result.messages if (m.external_id, m.url) not in seen]
                    if remaining:
                        await on_page(remaining, validated_request_ids=result.acquisition_metadata.get('validated_request_ids'))
                    if valid:
                        state['checkpoint']=result.next_checkpoint or committed_checkpoint
                        if options.get('roster'):
                            state['association_roster']=options['roster']
                        from ..poll_trace import validate_listing
                        validate_listing(events,result.acquisition_metadata.get('validated_request_ids'),since=page_event_offset)
                    if options.get("recovery") and valid:
                        head = self.states.get(
                            (b.binding_id, "IR:" + options["ir_spec"].endpoint_id)
                        )
                        if head and head["state"].get("checkpoint", {}) == checkpoint:
                            head["state"]["checkpoint"] = result.next_checkpoint
                            await self.persist(
                                self.store.save_unit,
                                source,
                                b,
                                "IR:" + options["ir_spec"].endpoint_id,
                                head["state"],
                                head["generation"],
                            )
                    state["retry_not_before"] = (
                        result.site_access_retry_not_before.isoformat()
                        if result.site_access_retry_not_before
                        else None
                    )
        except CollectionStopped as exc:
            reason = str(exc) or "COLLECTION_CONFIGURATION_CHANGED"
        except asyncio.CancelledError:
            reason = "CANCELLED"
            raise
        except Exception as exc:
            reason = getattr(exc, 'reason_code', None) or type(exc).__name__
            if 'ir_spec' in options and getattr(exc, 'retry_at', None):
                state['retry_not_before'] = exc.retry_at.isoformat()
                state['ir_provider_retry'] = getattr(exc, 'provider_retry', False)
            if reason in {'TimeoutError', 'site_queue_timeout', 'identity_queue_timeout'}:
                from ..publisher_http import capacity_snapshot
                http_timings['capacity_snapshot'] = capacity_snapshot()
            state["last_error_message"] = type(exc).__name__ + ":" + str(exc)[:300]
            log.warning(
                "collector request failed source=%s unit=%s reason=%s detail=%s",
                source.source_id,
                unit,
                reason,
                str(exc),
            )
        finally:
            finished = utc_now()
            if http_timings:
                state['http_timing'] = {**http_timings, **http_phase}
            # Timestamp-only work validates article metadata, not a fresh listing.
            # It is auxiliary (required=0) and cannot renew HEAD cadence evidence.
            valid = valid and (unit == 'TAIL:YAHOO_TIME' or any(
                e.get("role", "listing") == "listing"
                and e.get('list_validated') and e.get('proof_basis')=='TRANSPORT_SEND'
                and e.get("response_received_at")
                and not e.get("error_type")
                and (e.get("status_code") is None or 200 <= e["status_code"] < 400)
                for e in events
            ))
            if not valid and not reason:
                reason = "UNPROVEN_LISTING"
            if 'ir_spec' in options and not options.get('recovery'):
                attempts = [e for e in events if e.get('role', 'listing') == 'listing'
                            and e.get('proof_basis') == 'TRANSPORT_SEND']
                responses = [e for e in attempts if e.get('status_code') is not None]
                if responses:
                    state['ir_http_status'] = responses[-1]['status_code']
                elif attempts:
                    state['ir_http_status'] = None
                failures = state.get('ir_consecutive_failures',
                    old.get('checkpoint', {}).get('ir_state', {}).get('consecutive_failures', 0))
                state['ir_consecutive_failures'] = 0 if valid else failures + int(bool(attempts) and reason != 'CANCELLED')
                if valid:
                    state['last_error_message'] = None
                    state['retry_not_before'] = None
                    state.pop('ir_retry_route', None)
                    state.pop('ir_provider_retry', None)
                elif (responses and reason != 'CANCELLED' and state['ir_http_status'] in {403, 404}
                      and state['ir_consecutive_failures'] >= 2):
                    retry = finished + timedelta(seconds=30 if state['ir_consecutive_failures'] == 2 else 60)
                    if state.get('retry_not_before'):
                        retry = max(retry, datetime.fromisoformat(state['retry_not_before']))
                    state['retry_not_before'] = retry.isoformat()
                    state['ir_retry_route'] = options['ir_spec'].parser_parameters.get('http_route') or 'direct'
            next_due = epoch + timedelta(
                seconds=(max(0, int((finished - epoch).total_seconds() // period)) + 1) * period
            )
            dispatch = next_due
            if state.get("retry_not_before"):
                dispatch = max(dispatch, datetime.fromisoformat(state["retry_not_before"]))
            state.update(
                target_due_at=epoch.isoformat(),
                next_dispatch_at=dispatch.isoformat(),
                last_attempt_at=now.isoformat(),
                last_latency_ms=round((time.monotonic() - started) * 1000),
                last_error_code=reason,
                status=(
                    "succeeded" if valid else "deferred" if reason == 'identity_control_busy' else "failed"
                    if reason in {"HTTP_LISTING_FAILED_RSS_FALLBACK", "HTTP_LISTING_FAILED", "HTTP_RSS_BOTH_FAILED"}
                    else "partial" if page_committed else "failed"
                ),
            )
            from .acceptance import observe
            observe(source.source_id,due=due,dispatched=now,elapsed_ms=state['last_latency_ms'],
                    status=state['status'],timings=http_timings)
            if 'ir_spec' in options and reason == 'CANCELLED':
                # Keep cancellation in cycle history without replacing the last
                # actual publisher outcome during a normal collector cutover.
                for name in ('status', 'last_error_code', 'last_error_message'):
                    state[name] = old.get(name)
            # A failed persistence attempt must not leave the network clock due
            # and refetch the same unit every 100ms. Only scheduling moves here;
            # checkpoints/freshness advance after the durable commit below.
            for target in targets:
                record = self.states.get((target.binding_id, unit))
                if record and record["generation"] == generation:
                    record["state"].update(
                        next_dispatch_at=dispatch.isoformat(), last_attempt_at=now.isoformat()
                    )
            try:
                await self.persist(
                    self.store.finish,
                    source,
                    targets,
                    unit,
                    state,
                    generation,
                    run_id=run_id,
                    due=due,
                    dispatched=now,
                    requests=events,
                    valid=valid,
                    reason=reason,
                    capture_payloads=pending_pages,
                    page_committed=page_committed,
                )
                for target in targets:
                    record = self.states.get((target.binding_id, unit))
                    if record and record["generation"] == generation:
                        if self._continuations(record['state'].get('checkpoint',{})) != self._continuations(state.get('checkpoint',{})):
                            self._plan_dirty = True
                        record["state"].update(state)
                        if valid:
                            listings = [
                                e
                                for e in events
                                if e.get("role", "listing") == "listing"
                                and e.get("list_validated") and e.get("proof_basis") == "TRANSPORT_SEND"
                                and e.get("response_received_at")
                                and (e.get("status_code") is None or 200 <= e["status_code"] < 400)
                            ]
                            if listings:
                                record["state"].update(
                                    last_capture_at=listings[-1]["response_received_at"],
                                    last_success_at=finished.isoformat(),
                                )
            finally:
                REQUESTS.reset(trace)
                ACCESS_RESULTS.reset(access)
                REQUEST_GATE.reset(gate)
                DEMAND.reset(demand)
                POLL_TIMINGS.reset(timing_token)
                HTTP_PHASE.reset(phase_token)

    @staticmethod
    def _continuations(value):
        if not isinstance(value,dict):return ()
        keys={'tail_pending','done','head_at','head_revision','recovery_url','pending_timestamp_rows'}
        return tuple((k,canonical_json(v) if k in keys else Collector._continuations(v))
                     for k,v in sorted(value.items()) if k in keys or isinstance(v,dict))

    def add_payload(self, pages, source, targets, unit, messages, observed, run_id, bootstrap, *, associated=False):
        if not messages:
            return
        if source.source_id == 'sec_latest_filings' and not associated:
            groups=defaultdict(list)
            for message in messages:
                tickers=message.metadata.get('sec_latest',{}).get('target_tickers',[])
                indexes=tuple(i for i,b in enumerate(targets) if b.ticker in tickers)
                if indexes:groups[indexes].append(message)
            for indexes,subset in groups.items():
                self.add_payload(pages,source,[targets[i] for i in indexes],unit,subset,observed,run_id,False,associated=True)
            return
        if source.source_id == 'benzinga_news' and not associated:
            from ..adapters import _benzinga_row_has_ticker
            groups=defaultdict(list)
            for message in messages:
                indexes=tuple(i for i,b in enumerate(targets) if _benzinga_row_has_ticker(message.raw_payload,b.ticker))
                if indexes:
                    groups[indexes].append(message)
            for indexes, subset in groups.items():
                self.add_payload(pages,source,[targets[i] for i in indexes],unit,subset,observed,run_id,bootstrap,associated=True)
            return
        context = AdmissionContext(observed_at=datetime.fromisoformat(observed))
        from ..body_results import article_key, update_hint
        target_refs = [{"binding_id":b.binding_id,"ticker":b.ticker,
            "terms_revision":(self.config.terms.get(b.ticker) or (0,None))[0]} for b in targets]
        payload = {
            "generation": self.states[(targets[0].binding_id, unit)]["generation"],
            "source_id": source.source_id,
            "delivery_mode":source.delivery_mode,
            "targets":target_refs,
            "result":{"messages":[m.model_dump(mode="json") for m in messages]},
            "bootstrap":bootstrap,"admission":context.model_dump(mode="json")}
        target_scope=sorted({b.ticker for b in targets})
        keys=[sha256_text(canonical_json([source.source_id + (":test" if source.delivery_mode == "test" else ""),article_key(m,source.source_id),
              update_hint(m),target_scope])) for m in messages]
        payload["input_keys"] = keys
        for offset in range(0,len(messages),32):
            part={**payload,"result":{"messages":payload["result"]["messages"][offset:offset+32]},
                  "input_keys":keys[offset:offset+32]}
            part_key=sha256_text(canonical_json(sorted(keys[offset:offset+32])))
            pages.append((part,part_key,observed))

    async def ir(self, adapter, spec, binding, checkpoint, *, recovery=False):
        import json
        from ..corporate_ir.schema import IrEndpointState
        from ..corporate_ir.parsers import IrContractError, parse_listing, listing_fingerprint
        from ..corporate_ir.http import IrHttpError

        if checkpoint.get('retry_at') and datetime.fromisoformat(checkpoint['retry_at']) > utc_now():
            return PollResult(site_access_deferred=True, site_access_deferred_reason=checkpoint.get('error', 'IR_PROVIDER_BACKOFF'),
                              site_access_retry_not_before=datetime.fromisoformat(checkpoint['retry_at']),
                              next_checkpoint=checkpoint, window_done=False)
        state = IrEndpointState.model_validate(
            checkpoint.get("ir_state")
            or {"binding_id": binding.binding_id, "endpoint_id": spec.endpoint_id}
        )
        if state.config_revision and state.config_revision != spec.fingerprint and not recovery:
            state = state.model_copy(
                update={"etag": None, "last_modified": None, "representation_hash": None,
                        "checkpoint": {k: v for k, v in state.checkpoint.items() if k != 'listing_url'}}
            )
        if recovery:
            cp = dict(state.checkpoint)
            url = cp.get("recovery_url")
            if not url:
                return PollResult(acquisition_metadata={"query_attempt_count": 0})
            async with adapter.endpoint_lock(binding.binding_id, spec.endpoint_id + ":archive"):
                capture = await adapter.http.fetch(spec, url=url)
            if capture.status != 200:
                raise ValueError("IR_HISTORY_HTTP_" + str(capture.status))
            parser_spec = (
                spec.model_copy(update={"parser_ref": "coherent"})
                if spec.endpoint_id == "rklb.ir" and url != spec.entry_url
                else spec
            )
            messages, following = await asyncio.to_thread(
                parse_listing, parser_spec, capture.body, capture.url
            )
            found = set(cp.get("recovery_anchors", [])).intersection(m.url for m in messages)
            cp["recovery_url"] = None if found else following
            if found or not following:
                cp.pop("recovery_anchors", None)
                cp["coverage"] = "COMPLETE" if found else "PARTIAL_HISTORY_EXHAUSTED"
            state = state.model_copy(update={"checkpoint": cp})
            return PollResult(
                messages=messages, next_checkpoint={"ir_state": state.model_dump(mode="json")}
            )
        headers = {}
        if state.representation_hash:
            if state.etag:
                headers["If-None-Match"] = state.etag
            if state.last_modified:
                headers["If-Modified-Since"] = state.last_modified
        listing_spec = spec
        discovered_url = state.checkpoint.get('listing_url')
        if spec.endpoint_id == "qubt.press":
            # QCI creates its annual archive only with the first release.
            # Until then poll the landing page once, retaining the old hashes.
            archive = spec.entry_url.rstrip("/") + "/" + str(utc_now().year)
            if any(url.startswith(archive + "/") for url in state.checkpoint.get("items", {})):
                listing_spec = spec.model_copy(update={"entry_url": archive})
            if listing_spec.entry_url != discovered_url:
                headers = {}
                state = state.model_copy(update={"etag": None, "last_modified": None, "representation_hash": None})
            discovered_url = listing_spec.entry_url
        if spec.endpoint_id == 'snow.press' and discovered_url:
            from ..corporate_ir.snowflake import approved_listing_url
            if approved_listing_url(discovered_url):
                listing_spec = spec.model_copy(update={'entry_url': discovered_url})
        async with adapter.endpoint_lock(binding.binding_id, spec.endpoint_id):
            if spec.endpoint_id == "qubt.press" and not state.checkpoint.get("items"):
                capture = await adapter.http.fetch(spec, url=spec.entry_url)
                discovered_url = capture.url  # Validators belong to the annual baseline.
            else:
                capture = await adapter.http.fetch(listing_spec, headers=headers)
            if spec.endpoint_id == 'snow.press' and capture.status == 404:
                from ..corporate_ir.snowflake import LISTING_MODEL_URL, listing_url_from_model
                from ..poll_trace import REQUEST_ROLE
                role = REQUEST_ROLE.set('metadata')
                try:
                    model = await adapter.http.fetch(spec.model_copy(update={'entry_url': LISTING_MODEL_URL}))
                    if model.status != 200:
                        raise ValueError('listing model HTTP ' + str(model.status))
                    discovered_url = listing_url_from_model(json.loads(model.body), spec.entry_url)
                except Exception as exc:
                    raise IrHttpError(404, 'listing discovery: ' + str(exc)[:180],
                                      retry_at=utc_now()+timedelta(seconds=30)) from exc
                finally:
                    REQUEST_ROLE.reset(role)
                listing_spec = spec.model_copy(update={'entry_url': discovered_url})
                state = state.model_copy(update={'etag': None, 'last_modified': None, 'representation_hash': None})
                capture = await adapter.http.fetch(listing_spec)
        if capture.status == 429:
            from doxagent.content_enrichment.transport import retry_after
            retry_at = utc_now() + timedelta(seconds=retry_after(capture.headers.get('retry-after')) or 60)
            return PollResult(site_access_deferred=True, site_access_deferred_reason='IR_HTTP_429',
                              site_access_retry_not_before=retry_at, window_done=False,
                              next_checkpoint={**checkpoint, 'retry_at': retry_at.isoformat(), 'error': 'IR_HTTP_429'})
        if capture.status not in {200, 304}:
            from doxagent.content_enrichment.transport import retry_after
            delay = retry_after(capture.headers.get('retry-after'))
            raise IrHttpError(capture.status, retry_at=utc_now()+timedelta(seconds=delay) if delay else None,
                              provider_retry=bool(delay))
        if capture.status == 304 and not state.representation_hash:
            raise IrContractError("IR_304_WITHOUT_BASELINE")
        messages = []
        cp = dict(state.checkpoint)
        if discovered_url:
            cp['listing_url'] = discovered_url
        if capture.status == 200 and capture.digest != state.representation_hash:
            rows, following = await asyncio.to_thread(
                parse_listing, spec, capture.body, capture.url
            )
            previous = cp.get("items", {})
            recent = {}
            for m in rows:
                digest = listing_fingerprint(m)
                recent[m.url] = digest
                if previous.get(m.url) != digest:
                    messages.append(m)
            if spec.endpoint_id == "qubt.press" and listing_spec is spec and previous:
                # The landing page is a subset. Keep matching year history so
                # switching back to the full archive cannot replay older URLs.
                prefix = next(iter(recent)).rstrip("/").rsplit("/", 1)[0] + "/"
                recent = {**{k: v for k, v in previous.items() if k.startswith(prefix)}, **recent}
            cp["items"] = recent
            if previous and not set(previous).intersection(recent) and spec.endpoint_id != "qubt.press":
                cp.update(
                    coverage="PARTIAL_ANCHOR_LOST",
                    recovery_anchors=list(previous),
                    recovery_url=following or next(iter(spec.fallback_urls), None),
                )
        state = state.model_copy(
            update={
                "config_revision": spec.fingerprint,
                "checkpoint": cp,
                "representation_hash": capture.digest
                if capture.status == 200
                else state.representation_hash,
                "etag": capture.headers.get("etag", state.etag),
                "last_modified": capture.headers.get("last-modified", state.last_modified),
                "bootstrap_complete": True,
                "last_success_at": utc_now(),
                "status": "succeeded",
            }
        )
        return PollResult(
            messages=messages,
            next_checkpoint={"ir_state": state.model_dump(mode="json")},
            window_coverage="PARTIAL" if cp.get("recovery_url") else "COMPLETE",
        )
