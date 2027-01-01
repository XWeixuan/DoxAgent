"""Small journal-owned strategy facts; no ordinary Case or trade-execution writes."""

import hashlib
import json
from datetime import UTC, datetime

from .schema import NwdConfig

TERMINAL = {"DROPPED", "NO_TRADE", "INTENT_RECORDED", "FAILED", "EXPIRED", "CANCELLED"}


def now():
    return datetime.now(UTC).isoformat()


class NwdRepository:
    def __init__(self, journal):
        self.journal = journal
        self._pending_ready = False
        # The existing (namespace,key) primary key bounds all strategy queries.
        # Never scan the shared historical Runtime table to create indexes at startup.

    def config(self):
        return NwdConfig.model_validate(self.journal.get("nwd_control", "active", {}))

    def configure(self, values, revision):
        candidate = NwdConfig.model_validate({**self.config().model_dump(), **values})
        with self.journal.transaction(expand=False) as db:
            row = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='nwd_control' AND key='active'"
            ).fetchone()
            current = NwdConfig.model_validate(json.loads(row[0]) if row else {})
            if current.revision != revision:
                raise ValueError("NWD_REVISION_CHANGED")
            candidate = candidate.model_copy(
                update={
                    "revision": revision + 1,
                    "epoch": current.epoch
                    + int(
                        candidate.enabled != current.enabled
                        or candidate.test_mode != current.test_mode
                    ),
                }
            )
            self.put(db, "nwd_control", "active", candidate.model_dump())
        return candidate

    @staticmethod
    def put(db, namespace, key, value):
        db.execute(
            "INSERT INTO runtime_values VALUES(?,?,?) ON CONFLICT(namespace,key) "
            "DO UPDATE SET payload=excluded.payload",
            (namespace, key, json.dumps(value, ensure_ascii=False)),
        )
        if namespace == "nwd_cases":
            NwdRepository.queue(db, key, value)

    @staticmethod
    def queue(db, key, value):
        if value["status"] not in TERMINAL or value.get("ack_pending"):
            db.execute("INSERT OR IGNORE INTO runtime_values VALUES('nwd_pending',?,'{}')", (key,))
        else:
            db.execute("DELETE FROM runtime_values WHERE namespace='nwd_pending' AND key=?", (key,))

    def accept(self, message, source_id, candidates, publication, stream_id, epoch):
        config = self.config()
        if not config.enabled or config.epoch != epoch:
            return None
        # Bus publication identity preserves material updates and suppresses cross-source copies.
        identity = "nwd:" + hashlib.sha256(stream_id.encode()).hexdigest()
        value = dict(
            case_id=identity,
            strategy_id="NWD",
            target_ticker=None,
            title=message.title,
            status="W4N_PENDING",
            created_at=now(),
            updated_at=now(),
            source_id=source_id,
            message=message.model_dump(mode="json"),
            universe=(message.metadata.get("nwd") or {}).get("universe"),
            candidates=candidates,
            publication=publication,
            epoch=config.epoch,
            service_tier=config.service_tier,
            test_mode=config.test_mode,
            freshness_seconds=config.freshness_seconds,
            horizon=config.horizon,
            attempts=0,
        )
        encoded = self.journal.content.encode(value)
        with self.journal.transaction(expand=False) as db:
            row = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='nwd_control' AND key='active'"
            ).fetchone()
            current = NwdConfig.model_validate(json.loads(row[0]) if row else {})
            if not current.enabled or current.epoch != epoch:
                return None
            inserted = db.execute(
                "INSERT OR IGNORE INTO runtime_values VALUES('nwd_cases',?,?)", (identity, encoded)
            )
            if inserted.rowcount:
                self.queue(db, identity, value)
        return identity

    def pending(self):
        if not self._pending_ready:
            self.prepare_pending()
        with self.journal.transaction(write=False, expand=False) as db:
            rows = db.execute(
                "SELECT key FROM runtime_values WHERE namespace='nwd_pending' "
                "ORDER BY key LIMIT 128"
            ).fetchall()
        return [r[0] for r in rows]

    def prepare_pending(self):
        # Reconcile once per repository lifetime, including after an old release
        # has written Cases without maintaining this derived set. A durable v1
        # marker cannot prove that a rollback left the set up to date.
        with self.journal.transaction(expand=False) as db:
            db.execute("DELETE FROM runtime_values WHERE namespace='nwd_pending'")
            db.execute(
                "INSERT INTO runtime_values(namespace,key,payload) "
                "SELECT 'nwd_pending',key,'{}' FROM runtime_values WHERE namespace='nwd_cases' "
                "AND (json_extract(payload,'$.status') NOT IN ("
                + ",".join("?" for _ in TERMINAL)
                + ") OR json_extract(payload,'$.ack_pending')=1)",
                tuple(sorted(TERMINAL)),
            )
            # Retain compatibility with the already released reader of this marker.
            self.put(db, "nwd_control", "pending_v1", {"ready": True})
        self._pending_ready = True

    def transition(self, identity, status, **updates):
        encoded_updates = json.loads(self.journal.content.encode(updates))
        with self.journal.transaction(expand=False) as db:
            row = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='nwd_cases' AND key=?",
                (identity,),
            ).fetchone()
            if not row:
                raise KeyError(identity)
            # Content is already resolved by the caller; small scalar changes preserve Native refs.
            value = json.loads(row[0])
            if value["status"] in TERMINAL:
                return value["status"]
            cfg = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='nwd_control' AND key='active'"
            ).fetchone()
            config = NwdConfig.model_validate(json.loads(cfg[0]) if cfg else {})
            if not config.enabled or value["epoch"] != config.epoch:
                status = "CANCELLED"
            value.update(encoded_updates, status=status, updated_at=now())
            if updates.get("w3_receipt", {}).get("job_id"):
                value["ack_pending"] = True
            if status in TERMINAL and value.get("worker_job_id"):
                value["ack_pending"] = True
            if status == "INTENT_RECORDED":
                decision = updates["w3_result"]
                assert decision["decision"] in {"LONG", "SHORT"}
                intent = dict(
                    intent_id=identity,
                    case_id=identity,
                    strategy_id="NWD",
                    target_ticker=value["target_ticker"],
                    mode="INTENTS_ONLY",
                    decision=decision,
                    created_at=value["updated_at"],
                )
                if "liquidity" in value:
                    intent["liquidity"] = value["liquidity"]
                db.execute(
                    "INSERT OR IGNORE INTO runtime_values VALUES('nwd_intents',?,?)",
                    (identity, json.dumps(intent, ensure_ascii=False)),
                )
            self.put(db, "nwd_cases", identity, value)
        return status

    def acknowledge(self, identity):
        with self.journal.transaction(expand=False) as db:
            db.execute(
                "UPDATE runtime_values SET payload=json_set(payload,'$.ack_pending',json('false')) "
                "WHERE namespace='nwd_cases' AND key=?",
                (identity,),
            )
            row = db.execute(
                "SELECT json_extract(payload,'$.status') FROM runtime_values "
                "WHERE namespace='nwd_cases' AND key=?",
                (identity,),
            ).fetchone()
            if row:
                self.queue(db, identity, {"status": row[0], "ack_pending": False})

    def list_cases(self, limit=50):
        with self.journal.transaction(write=False, expand=False) as db:
            rows = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='nwd_cases' "
                "ORDER BY json_extract(payload,'$.created_at') DESC,key LIMIT ?",
                (limit,),
            ).fetchall()
        return [{k: v for k, v in json.loads(r[0]).items() if k != "message"} for r in rows]

    def detail(self, identity):
        value = self.journal.get("nwd_cases", identity)
        if value and isinstance(value.get("message"), dict):
            body = value["message"].get("body")
            if isinstance(body, dict):
                value["message"]["body"] = self.journal.content.decode(body)
        return value
