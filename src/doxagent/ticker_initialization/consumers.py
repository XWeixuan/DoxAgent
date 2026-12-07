"""Revision admission performed by the real Bus/Runtime worker loops, not the initializer."""

from __future__ import annotations

import logging
import json

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Thread
from typing import TYPE_CHECKING, Any

from doxagent.message_bus_v2.schema import TickerMonitoringStatus
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.runtime_scheduler.schema import TickerRunStatus

from .configuration import CandidateConfiguration
from .repository import InitializationRepository

if TYPE_CHECKING:
    from doxagent.runtime_scheduler.service import UnifiedRuntimeSchedulerService


@contextmanager
def consumer_heartbeat(
    control: InitializationRepository | None,
    worker: str,
    usable: Callable[[dict[str, Any]], bool],
    *,
    interval: float = 15,
    pulse_batch=None,
) -> Iterator[None]:
    """Keep only already-admitted revisions alive while a poll/case is executing.

    Never admit a new pointer on this thread: admission and input loading belong
    to the main consumer loop. The thread dies with its process or enclosing call.
    """
    if control is None:
        yield
        return
    stop = Event()

    def pulse() -> None:
        # A process-lifetime pulse must discover new installed revisions as well
        # as recover an expired heartbeat; it must never install configuration.
        while not stop.is_set():
            try:
                if pulse_batch is not None:
                    pulse_batch()
                    stop.wait(interval)
                    continue
                for revision in control.active_revisions():
                    if (
                        control.current_revision_admitted(
                            revision["ticker"], revision["revision_id"], worker
                        )
                        and usable(revision)
                        and not control.revision_acknowledged(
                            revision["ticker"], revision["revision_id"], worker, max_age=interval
                        )
                    ):
                        control.acknowledge_revision(
                            revision["ticker"], revision["revision_id"], worker
                        )
            except Exception:
                logging.getLogger(__name__).exception(
                    "activation heartbeat deferred worker=%s", worker
                )
            stop.wait(interval)

    thread = Thread(target=pulse, name=f"initialization-{worker}-heartbeat", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)


def bus_revision_usable(bus: MessageBusV2Service, revision: dict[str, Any]) -> bool:
    state = bus.repository.get_ticker_state(revision["ticker"])
    return bool(
        state
        and state.status is TickerMonitoringStatus.RUNNING
        and _bus_configuration_head(bus, revision["ticker"])
        == revision["artifacts"]["monitoring_configuration"]["initialization_id"]
    )


def _bus_configuration_head(bus: MessageBusV2Service, ticker: str) -> str | None:
    # Admission/heartbeat runs every scheduler tick. Opening a CandidateConfiguration
    # also opens two repositories and executes their schema migrations.
    with bus.repository._connect() as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='initialization_config_head'"
        ).fetchone():
            return None
        row = db.execute(
            "SELECT initialization_id FROM initialization_config_head WHERE ticker=?", (ticker,)
        ).fetchone()
        return str(row[0]) if row else None


def admit_bus_revisions(control: InitializationRepository, bus: MessageBusV2Service) -> None:
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    if isinstance(control, InitializationRepository) and isinstance(bus.repository, MessageBusV2Repository):
        owner = getattr(bus, '_bus_admission', None)
        if owner is None:
            from .bus_admission import BusAdmission
            owner = bus._bus_admission = BusAdmission(control, bus)
        owner.run(_admit_bus)
        return
    for revision in control.active_revisions():
        try:
            _admit_bus(control, bus, revision)
        except Exception as exc:
            try:
                control.admission_error(revision["ticker"], revision["revision_id"], "bus", exc)
            except Exception:
                pass
            logging.getLogger(__name__).warning(
                "bus activation pending ticker=%s operation=admit_bus db=%s error=%s sqlite_code=%s sqlite_name=%s",
                revision["ticker"],
                bus.repository.path.name,
                type(exc).__name__,
                getattr(exc, "sqlite_errorcode", None),
                getattr(exc, "sqlite_errorname", None),
            )


def _admit_bus(
    control: InitializationRepository, bus: MessageBusV2Service, revision: dict[str, Any]
) -> None:
    refs = revision["artifacts"]["monitoring_configuration"]
    head = _bus_configuration_head(bus, revision["ticker"])
    if head != refs["initialization_id"]:
        candidate = CandidateConfiguration(
            bus.repository.path, refs["initialization_id"], revision["ticker"], initialize=False
        )
        if head and candidate.installed():
            # An automatic rollback restores the immediately preceding portfolio.
            current = CandidateConfiguration(
                bus.repository.path, head, revision["ticker"], initialize=False
            )
            if current.previous_head() == candidate.initialization_id:
                current.rollback()
        candidate.install()
        if candidate.current_head() != candidate.initialization_id:
            raise ValueError("Message Bus configuration does not match active revision")
    state = bus.repository.get_ticker_state(revision["ticker"])
    with bus.repository._connect() as db:
        from doxagent.v2_control.mirror import state_in

        desired = state_in(db, revision["ticker"])
    if (
        state is None
        or head != refs["initialization_id"]
        or (
            desired
            and desired.get("admission_allowed")
            and state.status is not TickerMonitoringStatus.RUNNING
        )
    ):
        if state is not None and head == refs["initialization_id"] and revision.get("running_mode", "FULL") == "LIGHTWEIGHT":
            from doxagent.message_bus_v2.schema import UpdateActor
            state = bus.set_ticker_status(revision["ticker"], TickerMonitoringStatus.RUNNING, actor=UpdateActor.SYSTEM)
        else:
            state = bus.start_ticker(revision["ticker"])
    if state.status is TickerMonitoringStatus.RUNNING and not control.revision_acknowledged(
        revision["ticker"], revision["revision_id"], "bus", max_age=15
    ):
        control.acknowledge_revision(revision["ticker"], revision["revision_id"], "bus")


def admit_runtime_revisions(
    control: InitializationRepository,
    scheduler: UnifiedRuntimeSchedulerService,
) -> set[str]:
    ready: set[str] = set()
    proofs = getattr(scheduler, "_runtime_admission_proofs", None)
    if proofs is None:
        proofs = scheduler._runtime_admission_proofs = {}
    from doxagent.runtime_scheduler.repository import SQLiteRuntimeSchedulerRepository
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.v2_control.repository import ControlRepository
    import time

    journal = getattr(getattr(scheduler, "runtime_v2_service", None), "journal", None)
    batch = None
    if (isinstance(control, InitializationRepository) and isinstance(journal, RuntimeJournal)
        and isinstance(scheduler.repository, SQLiteRuntimeSchedulerRepository)):
        rows = control.runtime_admission_snapshot()
        revisions = [r[0] for r in rows]
        tickers = [r['ticker'] for r in revisions]
        identities = [r['revision_id'] for r in revisions]
        states = scheduler.repository.states_for(tickers)
        desired_states = ControlRepository(journal).states_for(tickers)
        policy_heads, policy_applied = {}, set()
        if tickers:
            with journal.transaction(write=False, expand=False, operation='admission.policy_proofs') as db:
                values = db.execute("SELECT namespace,key,payload FROM runtime_values WHERE "
                    "(namespace='policy_authorization_head' AND key IN (" + ','.join('?' for _ in tickers) + ")) OR "
                    "(namespace='policy_authorization_applied' AND key IN (" + ','.join('?' for _ in identities) + '))',
                    [*tickers, *identities]).fetchall()
            for v in values:
                if v['namespace'] == 'policy_authorization_head':
                    policy_heads[v['key']] = json.loads(v['payload'])
                else:
                    policy_applied.add(v['key'])
        batch = {r[0]['ticker']: (r[1], r[2], bool(r[2] == r[0]['revision_id'] and
                                               r[3] is not None and r[3] >= time.time()-15)) for r in rows}
        scheduler._ingress_round = dict(states=states, control=desired_states)
    else:
        revisions = control.active_revisions()
    for revision in revisions:
        ticker, identity = revision["ticker"], revision["revision_id"]
        try:
            if not (batch[ticker][0] == identity if batch is not None else control.current_revision_admitted(ticker, identity, "bus")):
                continue
            state = states.get(ticker) if batch is not None else scheduler.repository.get_state(ticker)
            from doxagent.persistent_runtime_v2.journal import RuntimeJournal
            from doxagent.v2_control.repository import ControlRepository

            journal = getattr(getattr(scheduler, "runtime_v2_service", None), "journal", None)
            desired = (
                (desired_states.get(ticker) if batch is not None else ControlRepository(journal).get(ticker))
                if isinstance(journal, RuntimeJournal)
                else None
            )
            if state and state.metadata.get("activation_revision_id") == identity:
                if state.status not in {TickerRunStatus.RUNNING, TickerRunStatus.DEGRADED} and not (
                    desired and desired.get("admission_allowed")
                ):
                    continue
            proof = (
                (identity, desired.get("epoch"), desired.get("requested_mode"))
                if desired
                else (identity, None, None)
            )
            current = bool(
                state
                and state.status in {TickerRunStatus.RUNNING, TickerRunStatus.DEGRADED}
                and state.metadata.get("activation_revision_id") == identity
                and state.metadata.get("v2_control_epoch") == proof[1]
                and state.metadata.get("v2_control_mode") == proof[2]
                and proofs.get(ticker) == proof
                and (batch[ticker][1] == identity if batch is not None else control.current_revision_admitted(ticker, identity, "runtime"))
            )
            if revision.get("running_mode", "FULL") == "LIGHTWEIGHT":
                pass
            elif current and batch is not None:
                current = policy_heads.get(ticker) == identity and identity in policy_applied
            elif current and isinstance(journal, RuntimeJournal):
                from doxagent.persistent_runtime_v2.policy_consumption import get_value

                with journal.transaction(write=False) as db:
                    current = (
                        get_value(db, "policy_authorization_head", ticker) == identity
                        and db.execute(
                            "SELECT 1 FROM runtime_values WHERE namespace=? AND key=?",
                            ("policy_authorization_applied", identity),
                        ).fetchone()
                        is not None
                    )
            if not current:
                proofs.pop(ticker, None)
                scheduler.admit_activation(ticker, identity)
                if batch is not None:
                    states[ticker] = scheduler.repository.get_state(ticker)
                    desired_states[ticker] = ControlRepository(journal).get(ticker)
            if (batch[ticker][2] if batch is not None else control.revision_acknowledged(
                ticker, identity, "runtime", max_age=15
            )) or control.acknowledge_revision(ticker, identity, "runtime"):
                proofs[ticker] = proof
                ready.add(ticker)
        except Exception as exc:
            try:
                control.admission_error(ticker, identity, "runtime", exc)
            except Exception:
                pass
            logging.getLogger(__name__).warning(
                "runtime activation pending for %s: %s", ticker, type(exc).__name__
            )
            continue
    return ready
