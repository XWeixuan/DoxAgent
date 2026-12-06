"""Bus-only change admission. Auxiliary read failures do not withdraw installed work."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path


class BusAdmission:
    def __init__(self, control, bus):
        self.control, self.bus = control, bus
        self._lock = threading.RLock()
        self._readers = {}
        self._key = None
        self._verified = {}
        self._installed = {}
        self._due = {}
        self._installed_heads = {}

    def _reader(self, path, row_factory=None):
        path = Path(path).resolve()
        if path not in self._readers:
            db = sqlite3.connect(
                path.as_uri() + "?mode=ro", uri=True, timeout=0.2, check_same_thread=False
            )
            if row_factory:
                db.row_factory = row_factory
            self._readers[path] = db
        return self._readers[path]

    def run(self, admit):
        with self._lock:
            db = self._reader(self.control.path, self.control.content.row)
            heads = tuple(
                tuple(r)
                for r in db.execute(
                    "SELECT ticker,revision_id FROM ticker_active_revision ORDER BY ticker"
                )
            )
            native = self._reader(self.bus.repository.path)
            native_heads = (
                dict(
                    native.execute(
                        "SELECT ticker,initialization_id FROM initialization_config_head"
                    )
                )
                if native.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='initialization_config_head'"
                ).fetchone()
                else {}
            )
            mirrors = (
                dict(native.execute("SELECT ticker,payload FROM v2_consumer_control"))
                if native.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='v2_consumer_control'"
                ).fetchone()
                else {}
            )
            states = dict(native.execute("SELECT ticker,status FROM ticker_monitoring_states"))
            active = dict(heads)
            self._installed = {
                t: r
                for t, r in self._installed.items()
                if active.get(t) == r
                and states.get(t) == "running"
                and native_heads.get(t) == self._installed_heads.get(t)
            }
            now = time.monotonic()
            reconciliation = 4
            for ticker, identity in heads:
                proof = (
                    identity,
                    native_heads.get(ticker),
                    mirrors.get(ticker),
                    states.get(ticker),
                )
                changed = self._verified.get(ticker) != proof
                if not changed:
                    if now < self._due.get(ticker, 0) or reconciliation <= 0:
                        continue
                    reconciliation -= 1
                try:
                    row = db.execute(
                        "SELECT payload FROM activation_revisions WHERE revision_id=?", (identity,)
                    ).fetchone()
                    revision = json.loads(row[0])
                    admit(self.control, self.bus, revision)
                    state = self.bus.repository.get_ticker_state(ticker)
                    current_head = native.execute(
                        "SELECT initialization_id FROM initialization_config_head WHERE ticker=?",
                        (ticker,),
                    ).fetchone()
                    installed_head = current_head[0] if current_head else None
                    self._verified[ticker] = (
                        identity,
                        installed_head,
                        mirrors.get(ticker),
                        state.status.value if state else None,
                    )
                    self._due[ticker] = now + 60
                    if (
                        state
                        and state.status.value == "running"
                        and installed_head
                        == revision["artifacts"]["monitoring_configuration"]["initialization_id"]
                    ):
                        self._installed[ticker] = identity
                        self._installed_heads[ticker] = installed_head
                    else:
                        self._installed.pop(ticker, None)
                except Exception as exc:
                    import logging

                    logging.getLogger(__name__).warning(
                        "bus admission deferred ticker=%s error=%s", ticker, type(exc).__name__
                    )
            self._verified = {t: r for t, r in self._verified.items() if t in active}
            self._due = {t: r for t, r in self._due.items() if t in active}
            self._installed_heads = {t: r for t, r in self._installed_heads.items() if t in active}

    def pulse(self):
        # Do not hold the admission lock across slow Candidate installation.
        installed = dict(self._installed)
        self.control.heartbeat_bus_revisions(installed)

    def close(self):
        with self._lock:
            for db in self._readers.values():
                db.close()
            self._readers.clear()
