"""Optional Bus-only transport scope. All ordinary targets retain their existing path."""

import os
import threading
from pathlib import Path

from . import SCOPE, SOURCES
from .observations import Observations, proof

_LOAD_LOCK = threading.Lock()


def observations(repository):
    if not hasattr(repository, "_nwd_observations"):
        with _LOAD_LOCK:
            if not hasattr(repository, "_nwd_observations"):
                repository._nwd_observations = Observations()
    return repository._nwd_observations


def capture(repository, message, source, observed_at, deferred):
    # An ordinary capture is already durable. Wire material assembled from a
    # speculative snapshot becomes usable only once its transaction commits.
    if source.source_id not in SOURCES or not message.metadata.get("wire_material", {}).get(
        "complete", True
    ):
        return
    history = observations(repository)
    item = proof(
        message,
        source.source_id,
        source.delivery_mode,
        observed_at,
        full=bool(
            (message.metadata.get("content_evidence") or {}).get("kind") == "FULL"
            or message.metadata.get("wire_material", {}).get("complete")
        ),
        default_language=source.content_language,
    )
    if deferred is None:
        history.remember(item)
    else:
        deferred.append((history, item))


def securities(repository):
    from .entities import Securities

    if not hasattr(repository, "_nwd_securities"):
        with _LOAD_LOCK:
            if not hasattr(repository, "_nwd_securities"):
                path = os.environ.get("DOXAGENT_NWD_SECURITIES_PATH") or str(
                    Path(__file__).with_name("securities.json")
                )
                repository._nwd_securities = Securities.load(path)
    return repository._nwd_securities


def engine(repository, ticker):
    if ticker != SCOPE:
        return repository.advanced_dedup
    if not hasattr(repository, "_nwd_dedup"):
        from .dedup import NwdDeduplication

        with _LOAD_LOCK:
            if not hasattr(repository, "_nwd_dedup"):
                repository._nwd_dedup = NwdDeduplication(body_bytes=4 * 1024 * 1024)
    return repository._nwd_dedup


async def process(worker, row, source, binding, message, decisions):
    from doxagent.message_bus_v2.distribution_repository import _complete_body_verified
    from doxagent.message_bus_v2.schema import utc_now

    from .rules import VERSION, screen

    if source.source_id not in SOURCES:
        return await worker._decision(decisions, row, "NO_PUBLIC_BODY")
    history = observations(worker.bus.repository)
    full = _complete_body_verified(message)
    item = proof(message, source.source_id, source.delivery_mode, row["first_seen_at"], full=full)
    if not full:
        history.remember(item)
        return await worker._decision(decisions, row, "NO_PUBLIC_BODY")
    if item.title in history.cold or item.url in history.cold:
        await worker.bus.storage.prepare(history.restore, worker.repository, item)
    history.remember(item)
    stamp = history.stamp(item)
    p = history.effective(item)
    seconds = 90 if binding.source_parameters.get("nwd_test_mode", False) else 60
    now = utc_now()
    reason = p.admission(now, seconds) if p else "TIME_UNKNOWN"
    if item.clock and item.clock.admission(now, seconds) == "FUTURE_PUBLICATION":
        reason = "FUTURE_PUBLICATION"
    if reason:
        return await worker._decision(decisions, row, "IRRELEVANT", error="NWD_" + reason)

    def filter_message():
        return screen(message, securities(worker.bus.repository))

    async with worker._cpu_slots:
        candidates, reason = await worker.bus.storage.cpu(filter_message)
    if reason:
        return await worker._decision(decisions, row, "IRRELEVANT", error="NWD_" + reason)
    md = dict(
        strategy_id=SCOPE,
        publication=p.model_dump(mode="json"),
        candidates=candidates,
        rules=VERSION,
        universe=securities(worker.bus.repository).version,
        epoch=binding.source_parameters.get("nwd_epoch"),
    )
    message = message.model_copy(update={"metadata": {**message.metadata, "nwd": md}})
    row["_nwd_observation"] = (history, item, seconds, stamp, p)
    row["_positive_regex"] = True
    await worker.publish(row, source, binding, message)


def reconcile(repository, bus, config):
    from doxagent.message_bus_v2.schema import (
        PollingConfig,
        TickerMonitoringState,
        TickerMonitoringStatus,
        TickerSourceBinding,
    )

    applied = repository.journal.get("nwd_control", "applied")
    if applied and applied["revision"] == config.revision:
        return
    if (
        applied
        and applied["epoch"] == config.epoch
        and applied["enabled"] == config.enabled
        or not applied
        and not config.enabled
        and bus.get_ticker_state(SCOPE) is None
    ):
        repository.journal.set("nwd_control", "applied", config.model_dump())
        return
    prepared_epoch = repository.journal.get("nwd_control", "prepared_epoch")
    if config.enabled and prepared_epoch != config.epoch:
        repository.journal.set("nwd_consumer", "offset", bus.latest_stream_offset(SCOPE))
        repository.journal.set("nwd_control", "prepared_epoch", config.epoch)
    with bus.transaction() as db:
        for sid in sorted(SOURCES):
            old = bus.get_binding(SCOPE + ":" + sid)
            source = bus.get_source(sid)
            binding = TickerSourceBinding(
                binding_id=SCOPE + ":" + sid,
                ticker=SCOPE,
                source_id=sid,
                enabled=config.enabled,
                version=(old.version if old else 0) + 1,
                source_parameters={"nwd_epoch": config.epoch, "nwd_test_mode": config.test_mode},
                polling=source.default_polling_config if source else PollingConfig(),
            )
            bus._save_binding_tx(db, binding)
        state = TickerMonitoringState(
            ticker=SCOPE,
            profile_id="nwd-transport",
            profile_version=1,
            status=TickerMonitoringStatus.RUNNING
            if config.enabled
            else TickerMonitoringStatus.PAUSED,
        )
        db.execute(
            "INSERT INTO ticker_monitoring_states(ticker,status,data_json) VALUES(?,?,?) "
            "ON CONFLICT(ticker) DO UPDATE SET status=excluded.status,data_json=excluded.data_json",
            (SCOPE, state.status.value, state.model_dump_json()),
        )
    repository.journal.set("nwd_control", "applied", config.model_dump())
