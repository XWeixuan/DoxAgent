"""Read-only NWD display projection; never expand receipts or unrelated Runtime history."""

import json

from doxagent.nwd.schema import NwdConfig

SUMMARY = """
 key AS case_id,
 json_extract(payload,'$.title') AS title,
 json_extract(payload,'$.status') AS status,
 json_extract(payload,'$.created_at') AS created_at,
 json_extract(payload,'$.updated_at') AS updated_at,
 json_extract(payload,'$.source_id') AS source_id,
 json_extract(payload,'$.target_ticker') AS target_ticker,
 json_extract(payload,'$.w4n_result.decision') AS w4n_decision,
 json_extract(payload,'$.w3_result.decision') AS w3_decision,
 CASE WHEN json_type(payload,'$.w4n_result.decision') IS NULL
      THEN json_extract(payload,'$.w4n_result') END AS w4n_reference,
 CASE WHEN json_type(payload,'$.w3_result.decision') IS NULL
      THEN json_extract(payload,'$.w3_result') END AS w3_reference
"""


class NwdView:
    def __init__(self, journal):
        self.journal = journal

    def result(self, value):
        return self.journal.content.decode(value) if value is not None else None

    def summary(self, row):
        value = dict(row)
        for node in ("w4n", "w3"):
            reference = value.pop(node + "_reference", None)
            if reference:
                result = self.result(json.loads(reference))
                value[node + "_decision"] = result.get("decision")
        return value

    def status(self, limit):
        with self.journal.transaction(write=False, expand=False) as db:
            # The namespace/key primary key bounds this read, even without optional indexes.
            rows = db.execute(
                "SELECT " + SUMMARY + " FROM runtime_values WHERE namespace='nwd_cases' "
                "ORDER BY json_extract(payload,'$.created_at') DESC,key"
            ).fetchall()
            intents = db.execute(
                "SELECT count(*) FROM runtime_values WHERE namespace='nwd_intents'"
            ).fetchone()[0]
            config = dict(
                db.execute(
                    "SELECT key,payload FROM runtime_values WHERE namespace='nwd_control' "
                    "AND key IN ('active','applied')"
                ).fetchall()
            )
        metrics = dict(
            admitted=len(rows),
            w4n_pass=0,
            w4n_drop=0,
            intents=intents,
            active=0,
            expired=0,
            failed=0,
        )
        cases = []
        for index, row in enumerate(rows):
            value = dict(row)
            # A rare long W4N result can be Native-backed. Resolve that result only,
            # outside the read transaction; message and telemetry files stay untouched.
            if value["w4n_reference"]:
                result = self.result(json.loads(value["w4n_reference"]))
                value["w4n_decision"] = result.get("decision")
                value["w4n_reference"] = None
            metrics["w4n_pass"] += value["w4n_decision"] == "PASS"
            metrics["w4n_drop"] += value["w4n_decision"] == "DROP"
            metrics["active"] += value["status"] in {
                "W4N_PENDING",
                "W4N_RUNNING",
                "W3_PENDING",
                "W3_RUNNING",
            }
            metrics["expired"] += value["status"] == "EXPIRED"
            metrics["failed"] += value["status"] == "FAILED"
            if index < limit:
                cases.append(self.summary(value))
        return dict(
            config=NwdConfig.model_validate(json.loads(config.get("active", "{}"))).model_dump(),
            effective=json.loads(config["applied"]) if "applied" in config else None,
            metrics=metrics,
            cases=cases,
        )

    def case(self, identity):
        with self.journal.transaction(write=False, expand=False) as db:
            row = db.execute(
                "SELECT payload FROM runtime_values WHERE namespace='nwd_cases' AND key=?",
                (identity,),
            ).fetchone()
        if row is None:
            return None
        raw = json.loads(row[0])
        w4n, trade = self.result(raw.get("w4n_result")), self.result(raw.get("w3_result"))
        summary = {
            name: raw.get(name)
            for name in (
                "case_id",
                "title",
                "status",
                "created_at",
                "updated_at",
                "source_id",
                "target_ticker",
            )
        }
        summary.update(
            w4n_decision=w4n.get("decision") if w4n else None,
            w3_decision=trade.get("decision") if trade else None,
        )
        message = self.result(raw.get("message"))
        publication = raw.get("publication")
        if publication:
            # The observation bound is internal to dispatch, outside the V2 wire contract.
            publication.pop("first_seen_at", None)
        value = dict(
            summary=summary,
            publication=publication,
            candidates=[
                {name: c.get(name) for name in ("ticker", "name")}
                for c in (self.result(raw.get("candidates")) or [])
            ],
            w4n=w4n,
            trade=trade,
            error=raw.get("error"),
            attempts=raw.get("attempts", 0),
            freshness_seconds=raw.get("freshness_seconds", 60),
            test_mode=raw.get("test_mode", False),
            message={
                name: self.result(message.get(name))
                for name in ("title", "body", "url", "published_at")
            }
            if message
            else None,
        )
        return dict(
            state="AVAILABLE",
            data=value,
            reason=None,
            coverage=dict(
                state="COMPLETE", reasons=[], known_count=1, excluded_count=0, observed_through=None
            ),
        )
