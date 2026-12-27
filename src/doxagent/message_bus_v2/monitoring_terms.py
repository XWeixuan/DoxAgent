"""Versioned, ticker-owned search and distribution monitoring definitions."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Literal

import regex
from pydantic import Field, field_validator, model_validator

from .repository import MessageBusV2Repository
from .schema import (
    AcquisitionMode,
    BusModel,
    SourceDefinition,
    TickerSourceBinding,
    canonical_json,
    sha256_text,
    utc_now,
)


def language_requirements(
    sources: Iterable[SourceDefinition], bindings: Iterable[TickerSourceBinding], *, massive: bool = False
) -> dict[str, list[str]]:
    """Languages consumed by the supplied active subscriptions, regardless of adapter."""
    subscribed = {
        binding.source_id for binding in bindings
        if binding.enabled and binding.tombstoned_at is None
    }
    requirements: dict[str, list[str]] = {}
    for source in sources:
        if (
            source.source_id in subscribed and source.enabled and source.content_language
            and source.acquisition_mode
            in ({AcquisitionMode.MASSIVE_DISTRIBUTION} if massive else {AcquisitionMode.BY_SEARCH, AcquisitionMode.BY_DISTRIBUTION})
        ):
            requirements.setdefault(source.content_language, []).append(source.source_id)
    return {language: sorted(ids) for language, ids in sorted(requirements.items())}


class L1Concept(BusModel):
    concept_id: str
    expressions: dict[str, str]

    @field_validator("expressions")
    @classmethod
    def _expressions(cls, value: dict[str, str]) -> dict[str, str]:
        if not value or any(
            not item.strip() or "|" in item or re.search(r"\bOR\b", item, re.I)
            for item in value.values()
        ):
            raise ValueError("L1 expressions must be nonempty and cannot contain OR syntax")
        return {language: item.strip() for language, item in value.items()}


class L2Term(BusModel):
    literal: str | None = None
    regex: str | None = None
    field: Literal["all", "title", "summary", "body"] = "all"
    case_sensitive: bool = False
    whole_word: bool = False

    @model_validator(mode="after")
    def _one_pattern(self) -> L2Term:
        if bool(self.literal) == bool(self.regex):
            raise ValueError("exactly one of literal or regex is required")
        return self


class L2Group(BusModel):
    id: str
    any: list[L2Term] = Field(default_factory=list)
    all: list[L2Term] = Field(default_factory=list)
    none: list[L2Term] = Field(default_factory=list)

    @model_validator(mode="after")
    def _positive(self) -> L2Group:
        if not self.any and not self.all:
            raise ValueError("L2 group needs a positive condition")
        return self


class L2Language(BusModel):
    groups: list[L2Group]


class RelevanceDefinition(BusModel):
    relevant: str = Field(min_length=1)
    irrelevant: str = Field(min_length=1)


class TickerMonitoringTerms(BusModel):
    ticker: str
    expected_revision: int = Field(ge=0)
    x_accounts: list[str] = Field(default_factory=list, max_length=20)
    l1_concepts: list[L1Concept] = Field(min_length=1, max_length=3)
    l2: dict[str, L2Language]
    massive_l2: dict[str, L2Language] = Field(default_factory=dict)
    massive_fastlane: dict[str, L2Language] = Field(default_factory=dict)
    definition: RelevanceDefinition

    @field_validator('x_accounts')
    @classmethod
    def _accounts(cls, values):
        result=[]
        for value in values:
            value=value.strip().removeprefix('@').lower()
            if not re.fullmatch(r'[a-z0-9_]{1,15}',value):
                raise ValueError('/x_accounts: use X account handles, without URLs')
            if value not in result:result.append(value)
        return result

    @field_validator("ticker")
    @classmethod
    def _ticker(cls, value: str) -> str:
        return value.strip().upper()

    @model_validator(mode="after")
    def _unique(self) -> TickerMonitoringTerms:
        ids = [item.concept_id for item in self.l1_concepts]
        if len(ids) != len(set(ids)):
            raise ValueError("L1 concept_id must be unique")
        return self

    def validate_languages(self, languages: set[str]) -> None:
        for language in sorted(languages):
            if any(language not in concept.expressions for concept in self.l1_concepts):
                raise ValueError(f"missing L1 language: {language}")
            if language not in self.l2 or not self.l2[language].groups:
                raise ValueError(f"missing L2 language: {language}")


def validate_terms(terms: TickerMonitoringTerms, languages: set[str]) -> None:
    """The CLI and HTTP control path share the same admission rules."""
    terms.validate_languages(languages)
    if not terms.definition.relevant.strip() or not terms.definition.irrelevant.strip():
        raise ValueError("/definition: relevant and irrelevant must not be blank")
    for scope in ("l2", "massive_l2", "massive_fastlane"):
        validate_rule_map(getattr(terms, scope), scope)


def validate_rule_map(rule_map, scope="l2"):
    for language, rules in rule_map.items():
        ids: set[str] = set()
        for index, group in enumerate(rules.groups):
            path = f"/{scope}/{language}/groups/{index}"
            if not group.id.strip() or group.id in ids:
                raise ValueError(f"{path}/id: group id must be nonempty and unique")
            ids.add(group.id)
            for bucket in ("any", "all", "none"):
                for number, item in enumerate(getattr(group, bucket)):
                    term_path = f"{path}/{bucket}/{number}"
                    if item.literal is not None and not item.literal.strip():
                        raise ValueError(f"{term_path}/literal: value must not be blank")
                    if item.regex is not None:
                        try:
                            regex.compile(
                                item.regex, 0 if item.case_sensitive else regex.IGNORECASE
                            )
                        except regex.error as exc:
                            raise ValueError(f"{term_path}/regex: invalid regex: {exc}") from None


def prepare_terms(terms, saved, languages, massive_languages):
    """Normalize only at edit time. A later Fast edit never widens existing recall."""
    prior = saved or {}
    merged = terms.model_dump(mode="json")
    for key in ("massive_l2", "massive_fastlane"):
        if key not in terms.model_fields_set:
            merged[key] = prior.get(key, {})
    full = dict(merged["massive_l2"])
    for lang, rules in merged["massive_fastlane"].items():
        if (rules["groups"] and not full.get(lang, {}).get("groups")
                and not prior.get("massive_l2", {}).get(lang, {}).get("groups")):
            full[lang] = rules
    terms = TickerMonitoringTerms.model_validate({**merged, "massive_l2": full})
    validate_terms(terms, languages)
    for lang in massive_languages:
        if lang not in full or not full[lang]["groups"]:
            raise ValueError(f"/massive_l2/{lang}: MASSIVE_TERMS_MISSING")
    # Empty Fast maps are omitted on disk so restored heads work with older readers.
    payload = canonical_json(terms.model_dump(
        mode="json", exclude=set() if terms.massive_fastlane else {"massive_fastlane"}
    ))
    if len(payload.encode("utf-8")) > 65536:
        raise ValueError("monitoring terms exceed 64 KiB")
    return terms, payload


class MonitoringTermsService:
    def __init__(self, repository: MessageBusV2Repository) -> None:
        self.repository = repository
        if not getattr(repository,'initialize',True):return
        with repository.transaction() as db:
            migrate(db)

    def required_languages(self, ticker: str | None = None) -> set[str]:
        return set(language_requirements(
            self.repository.list_sources(),
            self.repository.list_bindings(ticker=ticker.upper() if ticker else None),
        ))

    def seed_accounts(self, terms):
        # A requested X binding can be prepared before a candidate ticker has
        # its first governed terms. Seed once; later explicit clears stay clear.
        if terms.ticker in {'COIN','XENE','RGNX','PRAX','CGEM','SMMT'} and terms.expected_revision == 0 and not terms.x_accounts:
            from .x_official import ACCOUNTS, SOURCE_ID
            binding = self.repository.get_binding(terms.ticker+':'+SOURCE_ID)
            if binding and binding.enabled and terms.ticker in ACCOUNTS:
                terms = terms.model_copy(update={'x_accounts':[a.lower() for a in ACCOUNTS[terms.ticker]]})
        return terms

    def prepare(self, terms: TickerMonitoringTerms):
        terms = self.seed_accounts(terms)
        found = self.get(terms.ticker) if terms.expected_revision else None
        saved = found[1].model_dump(mode="json") if found else None
        sources = self.repository.list_sources()
        bindings = self.repository.list_bindings(ticker=terms.ticker)
        return prepare_terms(terms, saved, set(language_requirements(sources, bindings)),
                             language_requirements(sources, bindings, massive=True))

    def apply(self, terms: TickerMonitoringTerms, *, actor: str, snapshot=None) -> int:
        if snapshot is None:
            terms, payload = self.prepare(terms)
        else:
            # Control already has a consistent binding and head snapshot in this transaction.
            terms, payload = prepare_terms(
                self.seed_accounts(terms), snapshot["configuration"],
                set(snapshot["required_languages"]), snapshot["massive_required_languages"]
            )
        created_at = utc_now().isoformat()
        with self.repository.transaction() as db:
            row = db.execute(
                "SELECT current_revision FROM ticker_monitoring_terms WHERE ticker=?",
                (terms.ticker,),
            ).fetchone()
            current = int(row[0]) if row else 0
            if terms.expected_revision != current:
                raise ValueError(f"revision conflict: current={current}")
            revision = current + 1
            db.execute(
                "INSERT INTO ticker_monitoring_term_revisions VALUES(?,?,?,?,?,?)",
                (terms.ticker, revision, payload, sha256_text(payload), actor, created_at),
            )
            db.execute(
                "INSERT INTO ticker_monitoring_terms VALUES(?,?,?) "
                "ON CONFLICT(ticker) DO UPDATE SET "
                "current_revision=excluded.current_revision,updated_at=excluded.updated_at",
                (terms.ticker, revision, created_at),
            )
        return revision

    def get(
        self, ticker: str, revision: int | None = None
    ) -> tuple[int, TickerMonitoringTerms] | None:
        with self.repository._connect() as db:
            if revision is None:
                row = db.execute(
                    "SELECT current_revision FROM ticker_monitoring_terms WHERE ticker=?",
                    (ticker.upper(),),
                ).fetchone()
                if not row:
                    return None
                revision = int(row[0])
            row = db.execute(
                "SELECT config_json FROM ticker_monitoring_term_revisions "
                "WHERE ticker=? AND revision=?",
                (ticker.upper(), revision),
            ).fetchone()
        return (revision, TickerMonitoringTerms.model_validate(json.loads(row[0]))) if row else None

    def history(self, ticker: str) -> list[dict[str, str | int]]:
        with self.repository._connect() as db:
            rows = db.execute(
                "SELECT revision,config_hash,actor,created_at "
                "FROM ticker_monitoring_term_revisions WHERE ticker=? "
                "ORDER BY revision DESC",
                (ticker.upper(),),
            ).fetchall()
        return [dict(row) for row in rows]


def migrate(db) -> None:
    db.execute(
        "CREATE TABLE IF NOT EXISTS ticker_monitoring_terms "
        "(ticker TEXT PRIMARY KEY, current_revision INTEGER NOT NULL, updated_at TEXT NOT NULL)"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS ticker_monitoring_term_revisions "
        "(ticker TEXT NOT NULL, revision INTEGER NOT NULL, config_json TEXT NOT NULL, "
        "config_hash TEXT NOT NULL, actor TEXT NOT NULL, created_at TEXT NOT NULL, "
        "PRIMARY KEY(ticker,revision))"
    )
