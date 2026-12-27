"""Durable overflow for a blocked runtime writer. Single executor / single drainer."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from threading import Lock
from uuid import uuid4


class CallbackSpill:
    def __init__(self, path):
        self.path = Path(str(path) + ".ib-events")
        self.lock = Lock()
        self.pending = self.path.exists()
        self.page = self.db = None

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    def _open(self):
        if self.db is not None:
            return self.db
        db = sqlite3.connect(self.path, timeout=0.05, check_same_thread=False)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute(
            "CREATE TABLE IF NOT EXISTS queue("
            "id INTEGER PRIMARY KEY,token TEXT,account TEXT,kind TEXT,payload TEXT,stamp TEXT)"
        )
        self.db = db
        return db

    def append(self, row):
        # No runtime lock, broker call or thread handoff before the durable ACK.
        with self.lock, self._open() as db:
            self.pending = True
            db.execute("INSERT INTO queue VALUES(NULL,?,?,?,?,?)", (uuid4().hex, *row))

    def transfer(self, repo):
        # Only the existing event lane drains. Keep this page across busy retries.
        if not self.page:
            if not self.lock.acquire(blocking=False):
                raise sqlite3.OperationalError("database is locked")
            try:
                self.page = (
                    self._open().execute("SELECT * FROM queue ORDER BY id LIMIT 32").fetchall()
                )
                if not self.page:
                    self.pending = False
                    return
            finally:
                self.lock.release()
        last, token = self.page[-1][:2]
        with repo.transaction() as db:
            # Crash between commits: skip the prefix already in te_events.
            marker = db.execute("SELECT value FROM te_meta WHERE key='spill_ack'").fetchone()
            start = 0
            if marker:
                for idx, row in enumerate(self.page):
                    if row[1] == marker[0]:
                        start = idx + 1
                        break
            if start < len(self.page):
                db.executemany(
                    "INSERT INTO te_events(account,kind,payload,created_at) VALUES(?,?,?,?)",
                    (row[2:] for row in self.page[start:]),
                )
                db.execute("INSERT OR REPLACE INTO te_meta VALUES('spill_ack',?)", (token,))
            head = db.execute("SELECT max(id) FROM te_events").fetchone()[0]
        for account in {row[2] for row in self.page}:
            repo.event_heads[account] = max(repo.event_heads.get(account, 0), head)
        self._ack(last)

    def _ack(self, last):
        with self.lock:
            db = self._open()
            with db:
                db.execute("DELETE FROM queue WHERE id<=?", (last,))
            self.page = None
            self.pending = bool(db.execute("SELECT 1 FROM queue LIMIT 1").fetchone())
