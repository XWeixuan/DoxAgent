"""Desired configuration is activated only by the existing order writer."""

from __future__ import annotations

import json

from doxagent.persistent_runtime_v2.journal import digest

from .capital import CapitalLedger, get, put
from .planning import TradingConfig
from .schema import historical_profile, legacy_entry_profile

SCHEMA_VERSION = 3


def account_pin(db, environment):
    revision = get(db, "execution_account_profiles", environment)
    if revision:
        row = db.execute("SELECT payload FROM te_profiles WHERE revision=?", (revision,)).fetchone()
        if row:
            return {"revision": revision, "profile": json.loads(row[0])}
    return None


def active_in(db, ticker):
    return get(db, "execution_config_active", ticker)


def intent_trade_day(intent, now):
    from doxagent.semantic_clock import semantic_day

    return intent.get('market_trade_date') or semantic_day(now).isoformat()


def banned_in(db, ticker, now, *, trade_day=None):
    from doxagent.semantic_clock import semantic_day

    active = active_in(db, ticker)
    day = trade_day or semantic_day(now).isoformat()
    if active and day in active["configuration"].get("banned_semantic_dates", []):
        return dict(
            suppressed_semantic_date=day, suppression_policy_revision=active["applied_revision"]
        )
    return None


class ExecutionConfiguration:
    def __init__(self, journal):
        self.journal = journal

    def read(self, ticker):
        with self.journal.transaction(write=False) as db:
            desired = get(db, "execution_config_desired", ticker)
            active = active_in(db, ticker)
            accounts = {}
            for environment in ("LIVE", "PAPER"):
                pin = account_pin(db, environment)
                if pin:
                    profile = historical_profile(pin["profile"])
                    accounts[environment] = {
                        "account_type": profile.account_type,
                        "revision": pin["revision"],
                    }
            return {
                "ticker": ticker,
                "revision": (desired or {}).get("revision", 0),
                "configuration": (desired or {}).get(
                    "configuration", TradingConfig().model_dump(mode="json")
                ),
                "active": {k: v for k, v in active.items() if k != "execution_pin"}
                if active
                else None,
                "accounts": accounts,
                "error": get(db, "execution_config_errors", ticker),
            }

    def save(self, ticker, configuration, expected_revision, actor):
        if type(expected_revision) is not int or expected_revision < 0:
            raise ValueError("invalid configuration revision")
        config = TradingConfig.model_validate(configuration)
        with self.journal.transaction() as db:
            desired = get(db, "execution_config_desired", ticker)
            if (desired or {}).get("revision", 0) != expected_revision:
                raise ValueError("CONFIGURATION_REVISION_CHANGED")
            pin = account_pin(db, config.environment)
            if pin:
                config.validate_account(historical_profile(pin["profile"]).account_type)
            put(
                db,
                "execution_config_desired",
                ticker,
                dict(
                    revision=expected_revision + 1,
                    configuration=config.model_dump(mode="json"),
                    actor=actor,
                    saved_at=self.journal.clock().isoformat(),
                ),
            )
        return self.read(ticker)

    def apply(self, repo):
        """Apply allocations first, then publish changed configurations atomically."""
        for environment in ("LIVE", "PAPER"):
            with repo.transaction(write=False) as db:
                desired = get(db, "execution_capital_desired", environment)
                if not desired:
                    continue
                applied = get(db, "execution_capital_applied", environment)
                if applied and applied["identity"] == desired["identity"]:
                    continue
                pin = account_pin(db, environment)
            if not pin:
                continue
            account = pin["profile"]["expected_account_id"]
            if desired.get("account", account) != account:
                continue
            CapitalLedger(repo).allocate(
                account, desired["amount"], "allocation:" + desired["identity"],
                desired["reason"], actor=desired["actor"],
            )
            self.journal.set(
                "execution_capital_applied", environment,
                dict(identity=desired["identity"], amount=desired["amount"],
                     applied_at=self.journal.clock().isoformat()),
            )
        # The snapshot is a hint only. Re-evaluate under the writer before
        # applying anything, including changes to the account or its capital.
        with repo.transaction(write=False) as db:
            if next(self._changes(db), None) is None:
                return
        with repo.transaction() as db:
            for namespace, ticker, value in self._changes(db):
                if value is None:
                    db.execute(
                        "DELETE FROM runtime_values WHERE namespace=? AND key=?",
                        (namespace, ticker),
                    )
                    continue
                put(db, namespace, ticker, value)
                if namespace == "execution_config_active":
                    from doxagent.v2_control.repository import ControlRepository, control_in

                    state = control_in(db, ticker)
                    if state and state["mode"] != "MESSAGE_MONITORING":
                        mode = value["configuration"]["environment"] + "_TRADING"
                        state.update(mode=mode, requested_mode=mode, revision=state["revision"] + 1)
                        ControlRepository(self.journal)._save(
                            db, state, "trading.configuration.applied"
                        )

    def _changes(self, db):
        # Apply each bootstrap record before continuing to dependent rows.
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='v2_mode_binding'").fetchone():
            for (payload,) in db.execute(
                "SELECT payload FROM v2_mode_binding WHERE ticker='*'"
            ).fetchall():
                binding = json.loads(payload)
                env = binding.get("profile", {}).get("environment")
                if env and account_pin(db, env) is None:
                    yield "execution_account_profiles", env, binding["revision"]
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='v2_ticker_control'").fetchone():
            for (ticker,) in db.execute(
                "SELECT ticker FROM v2_ticker_control WHERE NOT EXISTS "
                "(SELECT 1 FROM runtime_values WHERE namespace='execution_config_desired' "
                "AND key=ticker)"
            ).fetchall():
                yield "execution_config_desired", ticker, dict(
                    revision=1,
                    configuration=TradingConfig().model_dump(mode="json"),
                    actor="default",
                    saved_at=self.journal.clock().isoformat(),
                )

        accounts = {}
        rows = db.execute(
            "SELECT d.key,d.payload,json_extract(a.payload,'$.applied_revision'),e.payload "
            "FROM runtime_values d LEFT JOIN runtime_values a "
            "ON a.namespace='execution_config_active' AND a.key=d.key "
            "LEFT JOIN runtime_values e ON e.namespace='execution_config_errors' AND e.key=d.key "
            "WHERE d.namespace='execution_config_desired'"
        ).fetchall()
        for ticker, payload, current, previous_error in rows:
            desired = json.loads(payload)
            try:
                config = TradingConfig.model_validate(desired["configuration"])
                if (current is None and config.environment == 'LIVE'
                        and config.exit_strategy is None):
                    # New LIVE tickers inherit the approved protection. An explicit
                    # NONE is an opt-out; existing frozen/active configurations stay intact.
                    config = config.model_copy(update=dict(exit_strategy='TBUFFERATR_V2',
                                                           trailing_profit_enabled=True))
                    desired = dict(desired, revision=desired['revision']+1,
                                   configuration=config.model_dump(mode='json'))
                    yield 'execution_config_desired', ticker, desired
                if config.environment not in accounts:
                    pin = account_pin(db, config.environment)
                    if pin is None:
                        raise ValueError("ACCOUNT_NOT_CONFIGURED")
                    profile = historical_profile(pin["profile"])
                    if legacy_entry_profile(pin["profile"]):
                        raise ValueError("LEGACY_PROFILE_REQUIRES_REIMPORT")
                    allocated = db.execute(
                        "SELECT 1 FROM te_capital_events WHERE account=? AND kind='ALLOCATION' "
                        "LIMIT 1",
                        (profile.expected_account_id,),
                    ).fetchone()
                    accounts[config.environment] = pin, profile, allocated
                pin, profile, allocated = accounts[config.environment]
                config.validate_account(profile.account_type)
                if not allocated:
                    raise ValueError("STRATEGY_CAPITAL_UNCONFIGURED")
            except ValueError as exc:
                error = dict(revision=desired["revision"], error=str(exc))
                if not previous_error or json.loads(previous_error) != error:
                    yield "execution_config_errors", ticker, error
                continue

            revision = digest(
                dict(
                    account_revision=pin["revision"],
                    ticker_revision=desired["revision"],
                    plan_schema_version=SCHEMA_VERSION,
                )
            )
            if current != revision:
                yield "execution_config_active", ticker, dict(
                    configuration=config.model_dump(mode="json"),
                    ticker_revision=desired["revision"],
                    account_revision=pin["revision"],
                    applied_revision=revision,
                    plan_schema_version=SCHEMA_VERSION,
                    execution_pin=pin,
                    applied_at=self.journal.clock().isoformat(),
                )
            if previous_error:
                yield "execution_config_errors", ticker, None
