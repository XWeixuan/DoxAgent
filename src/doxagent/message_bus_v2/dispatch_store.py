"""Article rosters, hot target rows and cold settled facts, with the same business key."""

from __future__ import annotations

import json

from .schema import canonical_json, sha256_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_dispatch_batches(
 article_key TEXT PRIMARY KEY,row_version INTEGER NOT NULL,ready_at TEXT,targets_json TEXT NOT NULL,contexts_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS live_dispatch_ready ON live_dispatch_batches(ready_at,article_key) WHERE ready_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS live_negative_facts(
 article_key TEXT PRIMARY KEY,row_version INTEGER NOT NULL,targets_json TEXT NOT NULL,contexts_json TEXT NOT NULL);
"""

COLD = frozenset({"IRRELEVANT", "NO_PUBLIC_BODY", "DEDUPLICATED"})
COLD_FIELDS = frozenset(
    {
        "ticker",
        "state",
        "source_id",
        "binding_id",
        "bootstrap",
        "created_at",
        "first_discovered_at",
        "first_poll_due_at",
        "initial_decision_at",
        "initial_decision",
    }
)
COLUMNS = (
    "article_key,ticker,source_id,binding_id,terms_revision,admission_json,bootstrap,state,due_at,"
    "claim_token,lease_until,decision_digest,published_digest,regex_result,jev_result,last_error,raw_id,"
    "standard_id,consumable_at,created_at,initial_decision_at,initial_decision,first_discovered_at,"
    "first_publish_kind,first_poll_due_at,processing_started_at,processing_input_revision"
).split(",")


def shape(key, value, contexts):
    row = dict.fromkeys(COLUMNS)
    row.update(value)
    row["article_key"] = key
    row["admission_json"] = contexts[value["context"]]
    row["terms_revision"] = value.get("terms_revision", 0)
    row["due_at"] = value.get("due_at") or row["created_at"]
    return row


class DispatchStore:
    @staticmethod
    def pending(db, key):
        record = db.execute(
            "SELECT targets_json,contexts_json FROM live_dispatch_batches WHERE article_key=?",
            (key,),
        ).fetchone()
        if not record:
            return {}
        contexts = json.loads(record[1])
        return {t: shape(key, value, contexts) for t, value in json.loads(record[0]).items()}

    @staticmethod
    def article(db, key):
        rows = {}
        for table in ("live_dispatch_batches", "live_negative_facts"):
            record = db.execute(
                "SELECT targets_json,contexts_json FROM " + table + " WHERE article_key=?", (key,)
            ).fetchone()
            if record:
                contexts = json.loads(record[1])
                rows.update(
                    {t: shape(key, value, contexts) for t, value in json.loads(record[0]).items()}
                )
        for row in db.execute("SELECT * FROM live_deliveries WHERE article_key=?", (key,)):
            if row["ticker"] in rows:
                raise RuntimeError("Duplicate dispatch representation")
            rows[row["ticker"]] = dict(row)
        return rows

    @staticmethod
    def _write_group(db, table, key, rows):
        targets, contexts = {}, {}
        for ticker, row in rows.items():
            admission = row["admission_json"]
            context = sha256_text(admission)[:24]
            if context in contexts and contexts[context] != admission:
                context = sha256_text(admission)
            contexts[context] = admission
            targets[ticker] = (
                {k: v for k, v in row.items() if k in COLD_FIELDS}
                if table == "live_negative_facts"
                else {
                    k: v
                    for k, v in row.items()
                    if k in COLUMNS and k not in {"admission_json", "article_key"} and v is not None
                }
            )
            targets[ticker]["context"] = context
        if not targets:
            db.execute("DELETE FROM " + table + " WHERE article_key=?", (key,))
            return
        encoded, encoded_context = canonical_json(targets), canonical_json(contexts)
        if table == "live_dispatch_batches":
            ready = min(
                (r["due_at"] for r in rows.values() if r["state"] == "PENDING"), default=None
            )
            db.execute(
                "INSERT INTO live_dispatch_batches VALUES(?,1,?,?,?) ON CONFLICT(article_key) DO UPDATE "
                "SET row_version=row_version+1,ready_at=excluded.ready_at,targets_json=excluded.targets_json,contexts_json=excluded.contexts_json "
                "WHERE targets_json<>excluded.targets_json OR contexts_json<>excluded.contexts_json OR ready_at IS NOT excluded.ready_at",
                (key, ready, encoded, encoded_context),
            )
        else:
            db.execute(
                "INSERT INTO live_negative_facts VALUES(?,1,?,?) ON CONFLICT(article_key) DO UPDATE "
                "SET row_version=row_version+1,targets_json=excluded.targets_json,contexts_json=excluded.contexts_json "
                "WHERE targets_json<>excluded.targets_json OR contexts_json<>excluded.contexts_json",
                (key, encoded, encoded_context),
            )

    @staticmethod
    def hot(db, row):
        values = [row.get(c) for c in COLUMNS]
        db.execute(
            "INSERT INTO live_deliveries("
            + ",".join(COLUMNS)
            + ") VALUES("
            + ",".join("?" for _ in COLUMNS)
            + ") "
            "ON CONFLICT(article_key,ticker) DO UPDATE SET "
            + ",".join(c + "=excluded." + c for c in COLUMNS[2:]),
            values,
        )

    @classmethod
    def save(cls, db, key, rows):
        if not db.execute("SELECT 1 FROM live_migrations WHERE name='compact-targets-active'").fetchone():
            # Transitional R3 reader-compatible build: retain the old backend
            # until R5's explicit handoff, with the same logical adapter.
            for row in rows.values():
                cls.hot(db,row)
            db.execute('DELETE FROM live_deliveries WHERE article_key=? AND ticker NOT IN '
                '(SELECT key FROM json_each(?))',(key,canonical_json(rows)))
            return
        pending, negative = {}, {}
        existing_hot = {
            r[0]
            for r in db.execute("SELECT ticker FROM live_deliveries WHERE article_key=?", (key,))
        }
        keep_hot = set()
        for ticker, row in rows.items():
            # Published refs, retries and model/config obligations stay independently indexed.
            no_owner = not any(
                row.get(k) for k in ("raw_id", "standard_id", "claim_token", "lease_until")
            )
            if row["state"] in COLD and no_owner:
                negative[ticker] = row
            elif row["state"] in {"WAIT_BODY", "PENDING"} and no_owner:
                pending[ticker] = row
            else:
                keep_hot.add(ticker)
                if ticker not in existing_hot:
                    cls.hot(db, row)
                else:
                    old = db.execute(
                        "SELECT * FROM live_deliveries WHERE article_key=? AND ticker=?",
                        (key, ticker),
                    ).fetchone()
                    if any(old[c] != row.get(c) for c in COLUMNS):
                        cls.hot(db, row)
        # Outbox filters exclude compact/negative changes; no per-target deletion events.
        for ticker in existing_hot - keep_hot:
            db.execute(
                "DELETE FROM live_deliveries WHERE article_key=? AND ticker=?", (key, ticker)
            )
        cls._write_group(db, "live_dispatch_batches", key, pending)
        cls._write_group(db, "live_negative_facts", key, negative)

    @classmethod
    def promote(cls, db, key, ticker):
        # Publishing one target does not re-encode the cold settled dictionary.
        hot = db.execute(
            "SELECT 1 FROM live_deliveries WHERE article_key=? AND ticker=?", (key, ticker)
        ).fetchone()
        if hot:
            return True
        for table in ("live_dispatch_batches", "live_negative_facts"):
            record = db.execute(
                "SELECT targets_json,contexts_json FROM " + table + " WHERE article_key=?", (key,)
            ).fetchone()
            if not record:
                continue
            targets, contexts = json.loads(record[0]), json.loads(record[1])
            value = targets.pop(ticker, None)
            if value is None:
                continue
            cls.hot(db, shape(key, value, contexts))
            cls._write_group(
                db, table, key, {t: shape(key, v, contexts) for t, v in targets.items()}
            )
            return True
        return False

    @classmethod
    def merge(cls, db, source, target):
        original, winner = cls.article(db, source), cls.article(db, target)
        for ticker, row in original.items():
            if ticker not in winner:
                winner[ticker] = dict(row, article_key=target, first_publish_kind=None)
            elif row.get("initial_decision_at") and (
                not winner[ticker].get("initial_decision_at")
                or winner[ticker]["initial_decision_at"] > row["initial_decision_at"]
            ):
                winner[ticker].update(
                    initial_decision_at=row["initial_decision_at"],
                    initial_decision=row["initial_decision"],
                )
        cls.save(db, target, winner)
        cls.save(db, source, {})


def accept_target(old, incoming, *, direct, old_binding_enabled):
    """Exact old accept ON CONFLICT reducer, independent of storage location."""
    if old is None:
        return incoming
    if (
        old.get("raw_id") is None
        and old["source_id"] != incoming["source_id"]
        and (direct or not old_binding_enabled)
    ):
        # A negative BroadTape rule is local to that distribution binding.
        # The direct subscription has its own admission, timings and no L2 gate.
        if (direct and old["source_id"] == "ibkr_broadtape_press"
                and incoming["source_id"] == "ibkr_news" and old["state"] == "IRRELEVANT"):
            return incoming
        old = dict(old)
        for field in (
            "source_id",
            "binding_id",
            "terms_revision",
            "first_discovered_at",
            "first_poll_due_at",
        ):
            old[field] = incoming[field]
        if old["state"] in {"L2_DUE", "CANCELLED", "CONFIG_INCOMPLETE", "ADMISSION_REJECTED"}:
            old["state"] = incoming["state"]
    return old
