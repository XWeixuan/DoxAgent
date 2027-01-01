"""Three small realtime facts: article work, ticker delivery and origin aliases.

Content/model preparation is explicitly outside the SQLite writer. No realtime
poll/distribution run or durable copy of an EnrichmentJob is created here.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
from collections import OrderedDict
from datetime import UTC, datetime, timedelta

from doxagent.nwd import SOURCES as NWD_SOURCES
from .admission import AdmissionContext, evaluate_admission
from .body_results import article_key, update_hint, RELEASE_SOURCES, verified_release
from .schema import canonical_json, new_id, sha256_text, utc_now
from .dispatch_store import DispatchStore, accept_target

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_migrations(name TEXT PRIMARY KEY,completed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS live_articles(
 article_key TEXT PRIMARY KEY,source_id TEXT NOT NULL,url TEXT NOT NULL,publisher TEXT NOT NULL DEFAULT '',
 material_hint TEXT NOT NULL,first_seen_at TEXT NOT NULL,input_ref TEXT NOT NULL,
 input_revision INTEGER NOT NULL DEFAULT 1,material_observed_at TEXT NOT NULL DEFAULT '',state TEXT NOT NULL,due_at TEXT NOT NULL,
 attempt INTEGER NOT NULL DEFAULT 0,claim_token TEXT,lease_until TEXT,first_fetch_at TEXT,ready_since TEXT,
 result_ref TEXT,outcome TEXT,body_digest TEXT,acquired_at TEXT,checked_at TEXT,
 revision INTEGER NOT NULL DEFAULT 0,last_error TEXT,next_check_at TEXT,work_kind TEXT NOT NULL,
 attempts_json TEXT NOT NULL DEFAULT '[]',validators_json TEXT NOT NULL DEFAULT '{}',title TEXT NOT NULL DEFAULT '',last_result_id TEXT,
 fetch_total INTEGER NOT NULL DEFAULT 0,full_total INTEGER NOT NULL DEFAULT 0,cache_total INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS live_article_due ON live_articles(state,due_at,article_key);
CREATE INDEX IF NOT EXISTS live_article_publisher ON live_articles(state,publisher,due_at);
CREATE INDEX IF NOT EXISTS live_article_active_due ON live_articles(publisher,due_at) WHERE state='FETCH_DUE' AND work_kind<>'recheck';
CREATE INDEX IF NOT EXISTS live_article_observed ON live_articles(first_seen_at,article_key);
CREATE TABLE IF NOT EXISTS live_deliveries(
 article_key TEXT NOT NULL,ticker TEXT NOT NULL,source_id TEXT NOT NULL,binding_id TEXT NOT NULL,
 terms_revision INTEGER NOT NULL,admission_json TEXT NOT NULL,bootstrap INTEGER NOT NULL,
 state TEXT NOT NULL,due_at TEXT NOT NULL,claim_token TEXT,lease_until TEXT,
 decision_digest TEXT,published_digest TEXT,regex_result INTEGER,jev_result REAL,last_error TEXT,
 raw_id TEXT,standard_id TEXT,consumable_at TEXT,created_at TEXT NOT NULL,
 PRIMARY KEY(article_key,ticker));
CREATE INDEX IF NOT EXISTS live_delivery_due ON live_deliveries(state,due_at,article_key);
CREATE TABLE IF NOT EXISTS live_origins(
 origin_key TEXT PRIMARY KEY,article_key TEXT NOT NULL,source_id TEXT NOT NULL,
 unit TEXT NOT NULL,material_hint TEXT NOT NULL,first_seen_at TEXT NOT NULL,targets_json TEXT NOT NULL DEFAULT '[]');
CREATE INDEX IF NOT EXISTS live_origin_article ON live_origins(article_key);
CREATE INDEX IF NOT EXISTS collection_acceptance_time ON collection_acceptances(accepted_at);
"""
from .dispatch_store import SCHEMA as DISPATCH_SCHEMA
SCHEMA += DISPATCH_SCHEMA



class LiveRepository:
    def __init__(self, bus_repository):
        self.bus = bus_repository
        self.path = self.bus.path
        self.spool = self.path.parent / "live-results"
        self._loaded = OrderedDict()
        self._loaded_bytes = 0
        self._loaded_lock = threading.Lock()
        self._spool_iterator = None

    def install(self):
        with self.bus.transaction() as db:
            db.executescript(SCHEMA)

            self.migrate(db)

    @staticmethod
    def migrate(db):
        from .test_delivery import install
        install(db)
        for table, fields in {
            "live_articles": {
                "delivery_mode": "TEXT NOT NULL DEFAULT 'production'",
                "material_observed_at": "TEXT NOT NULL DEFAULT ''",
                "attempts_json": "TEXT NOT NULL DEFAULT '[]'",
                "validators_json": "TEXT NOT NULL DEFAULT '{}'",
                "title": "TEXT NOT NULL DEFAULT ''",
                "last_result_id": "TEXT",
                "fetch_total": "INTEGER NOT NULL DEFAULT 0",
                "full_total": "INTEGER NOT NULL DEFAULT 0",
                "cache_total": "INTEGER NOT NULL DEFAULT 0",
                "fetch_round": "INTEGER NOT NULL DEFAULT 0",
                "initial_task_at": "TEXT", "initial_fetch_at": "TEXT",
                "processing_started_at": "TEXT", "processing_input_revision": "INTEGER",
                "initial_request_at": "TEXT",
                "ready_since": "TEXT",
                "admission_deferrals": "INTEGER NOT NULL DEFAULT 0",
                "admission_wait_ms": "INTEGER NOT NULL DEFAULT 0",
                "initial_result_at": "TEXT",
                "initial_outcome": "TEXT",
                "execution_spent_ms": "INTEGER NOT NULL DEFAULT 0",
                "first_task_at": "TEXT",
                "recovery_wait_started_at": "TEXT",
                "recovery_retry_count": "INTEGER NOT NULL DEFAULT 0",
                "budget_checkpoint": "TEXT",
            },
            "live_origins": {"targets_json": "TEXT NOT NULL DEFAULT '[]'"},
            "live_deliveries": {"initial_decision_at": "TEXT", "initial_decision": "TEXT",
                                "first_discovered_at": "TEXT",
                "first_publish_kind": "TEXT", "first_poll_due_at": "TEXT",
                "processing_started_at": "TEXT", "processing_input_revision": "INTEGER"},
        }.items():
            existing = {r[1] for r in db.execute("PRAGMA table_info(" + table + ")")}
            for field, definition in fields.items():
                if field not in existing:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {field} {definition}")

    def put(self, value):
        """Prepare an immutable document and all of its refs before BEGIN."""
        from doxagent.v2_read.native_content import MARKER
        from doxagent.v2_read.source_lifecycle import native_hashes

        encoded = self.bus.content.encode(value)
        raw = encoded.encode()
        digest = self.bus.content.files.put(raw)
        ref = canonical_json({MARKER: digest, "bytes": len(raw)})
        return ref, {digest, *native_hashes(encoded)}

    def load(self, ref, *, shared=False):
        # The root is an immutable encoded JSON document; expand its explicit
        # nested refs once, not by selecting data_json on a scalar queue query.
        with self._loaded_lock:
            cached = self._loaded.get(ref)
            if cached is not None:
                self._loaded.move_to_end(ref)
                return cached[1] if shared else copy.deepcopy(cached[1])
        value = self.bus.content.decode(json.loads(ref))
        value = self.bus.content.decode(value)
        from doxagent.v2_read.native_content import decoded_size
        size = decoded_size(value)
        if size <= 2 * 1024 * 1024:
            with self._loaded_lock:
                prior = self._loaded.pop(ref, None)
                self._loaded_bytes += size - (prior[0] if prior else 0)
                self._loaded[ref] = (size, value)
                while self._loaded_bytes > 2 * 1024 * 1024 or len(self._loaded) > 16:
                    _, removed = self._loaded.popitem(last=False)
                    self._loaded_bytes -= removed[0]
        return value if shared else copy.deepcopy(value)

    @staticmethod
    def _refs(db, owner, key, refs):
        db.execute("DELETE FROM artifact_ref WHERE owner_type=? AND owner_id=?", (owner, key))
        for digest in refs:
            db.execute(
                "INSERT INTO artifact(id,sha256,size,codec,location,class,created_at) "
                "VALUES(?,?,0,'json-chunks-v1',?,'BUSINESS',?) ON CONFLICT(id) DO NOTHING",
                (digest, digest, f"native-files/{digest[:2]}/{digest}", utc_now().isoformat()),
            )
            db.execute("INSERT OR IGNORE INTO artifact_ref VALUES(?,?,?)", (owner, key, digest))

    def prepare_input(
        self, source, targets, messages, *, observed_at, unit,
        bootstrap=False, admission=None, recheck=False,
    ):
        from .wire_stories import SOURCES, WireStories
        if source.source_id in SOURCES:
            return WireStories(self).prepare(source, targets, messages, observed_at=observed_at,
                unit=unit, bootstrap=bootstrap, admission=admission, recheck=recheck)
        return self._prepare_input(source, targets, messages, observed_at=observed_at,
            unit=unit, bootstrap=bootstrap, admission=admission, recheck=recheck)

    def _prepare_input(
        self,
        source,
        targets,
        messages,
        *,
        observed_at,
        unit,
        bootstrap=False,
        admission=None,
        recheck=False,
        wire_observations=None,
    ):
        from .schema import RawMessageInput

        context = admission or AdmissionContext(observed_at=datetime.fromisoformat(observed_at))
        from . import deduplication as dedup
        mappings = {}
        if source.source_id == 'google_news_search_rss':
            messages = list(messages)
            mappings = self.bus.polling.google_urls(
                [m.url if isinstance(m, RawMessageInput) else m['url'] for m in messages])
        rows = []
        bindings = {}
        def binding_for(identity):
            if identity not in bindings:
                bindings[identity] = self.bus.get_binding(identity)
            return bindings[identity]
        original_targets = targets
        for value in messages:
            message = (
                value
                if isinstance(value, RawMessageInput)
                else RawMessageInput.model_validate(value)
            )
            message = message.model_copy(update={"metadata": {**message.metadata, "_delivery_mode": source.delivery_mode}})
            targets = original_targets
            nwd_target = any(t[1] == 'NWD' for t in targets)
            if nwd_target or (source.source_id in NWD_SOURCES and hasattr(self.bus, "_nwd_observations")):
                from doxagent.nwd.bus import capture
                capture(self.bus, message, source, observed_at, wire_observations)
            if nwd_target:
                from doxagent.nwd.freshness import early_expired
                nwd_binding = binding_for(next(t[0] for t in targets if t[1] == 'NWD'))
                seconds = 90 if nwd_binding.source_parameters.get('nwd_test_mode', False) else 60
                if early_expired(message, source.source_id, utc_now(), seconds):
                    targets = [t for t in targets if t[1] != 'NWD']
                    if not targets:
                        continue
            if target := mappings.get(message.url):
                from urllib.parse import urlsplit
                host = (urlsplit(target).hostname or '').removeprefix('www.')
                domains = message.metadata.get('allowed_publisher_domains', [])
                if not domains or any(host == d or host.endswith('.' + d) for d in domains):
                    evidence = message.metadata.get('identity_evidence', {})
                    message = message.model_copy(update={'url': target, 'raw_url': message.raw_url or message.url,
                        'metadata': {**message.metadata, 'canonical_resolution': 'resolved',
                                     'identity_evidence': {**evidence, 'verified_urls': list(dict.fromkeys(
                                         [*evidence.get('verified_urls', []), message.url, target]))}}})
            if (
                not (
                    message.metadata.get("language")
                    or message.metadata.get("identity_evidence", {}).get("language")
                )
                and source.content_language
            ):
                message = message.model_copy(
                    update={
                        "metadata": {
                            **message.metadata,
                            "language": source.content_language.strip().lower(),
                        }
                    }
                )
            if not message.admission_context:
                message = message.model_copy(update={"admission_context": context})
            message = dedup.article_identity(message, source.source_id)
            from .ibkr_identity import story_id
            ibkr_story = story_id(message, source.source_id)
            if source.source_id == 'ibkr_news' and message.metadata.get('ibkr_content_kind') == 'empty':
                continue
            key, hint = article_key(message, source.source_id), update_hint(message)
            canonical = key
            wire_legacy_keys = []
            provider_alias = None
            if (source.source_id == 'yahoo_finance_news'
                and message.metadata.get('identity_evidence', {}).get('id_kind') == 'stable_article'
                and re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', message.external_id or '')):
                provider_alias = 'yahoo-uuid:' + message.external_id.lower()
            if (source.source_id == 'bloomberg_massive'
                and message.metadata.get('identity_evidence', {}).get('id_kind') == 'stable_article'
                and re.fullmatch(r'[A-Z0-9]{14}', message.external_id or '')):
                provider_alias = 'bloomberg-id:' + source.delivery_mode + ':' + message.external_id
            from .deduplication import article_url

            locator = article_url(
                message.url,
                message.metadata.get("identity_evidence", {}).get("url_kind", "unknown"),
            )
            if source.source_id == 'businesswire_massive':
                from .newswire_listing import businesswire_item_key
                locator = businesswire_item_key(message.url) or locator
            if source.source_id == 'bloomberg_massive' and provider_alias:
                locator = provider_alias
            lane = message.metadata.get("discovery_lane") if source.default_parameters.get("discovery_mode") == "http_rss_race" else None
            origin = sha256_text(
                canonical_json(
                    [
                        source.source_id + (":test" if source.delivery_mode == "test" else ""),
                        locator or message.external_id or message.source_item_key or message.url,
                        *([lane] if lane == "http" else []),
                    ]
                )
            )
            with self.bus._connect() as db:
                alias = db.execute(
                    "SELECT article_key FROM live_origins WHERE origin_key=?", ("canonical:" + key,)
                ).fetchone()
                key = alias[0] if alias else key
                if not alias and message.metadata.get('wire_material'):
                    legacy_keys = message.metadata['wire_material'].get('legacy_keys', [])
                    candidates = db.execute('SELECT article_key,input_ref FROM live_articles WHERE article_key IN '
                        '(SELECT value FROM json_each(?)) AND first_seen_at BETWEEN ? AND ? '
                        'ORDER BY first_seen_at,article_key LIMIT 8',
                        (canonical_json(legacy_keys),
                         (message.published_at-timedelta(hours=36)).isoformat(),
                         (message.published_at+timedelta(hours=36)).isoformat())).fetchall()
                    from .ibkr_identity import native_content
                    legacy = next((row for row in candidates if
                        native_content(self.load(row[1])['raw_payload']).language ==
                        native_content(message.raw_payload).language), None)
                    if legacy:
                        key = legacy[0]
                        wire_legacy_keys = legacy_keys[:1]
                if provider_alias:
                    alias = db.execute('SELECT article_key FROM live_origins WHERE origin_key=?',
                                       (provider_alias,)).fetchone()
                    key = alias[0] if alias else key
                prior = db.execute(
                    "SELECT a.input_ref,o.material_hint,a.material_observed_at,a.body_digest,a.material_hint,a.title,a.outcome FROM live_articles a "
                    "LEFT JOIN live_origins o ON o.origin_key=? WHERE a.article_key=?",
                    (origin, key),
                ).fetchone()
            reason = evaluate_admission(
                message.published_at, context, utc_now(), message.publication_time_basis
            )
            if source.source_id == 'sec_edgar' and prior:
                # Latest HTML/Atom and Submissions describe the same accepted
                # accession with different list labels/version fingerprints.
                # A sibling discovery is not a document content revision.
                saved = self.load(prior[0]) if message.metadata.get('sec_latest') else None
                if saved is None:
                    candidate=self.load(prior[0])
                    if candidate.get('metadata',{}).get('sec_latest'):saved=candidate
                if (saved and saved.get('external_id')==message.external_id
                        and saved.get('metadata',{}).get('sec_filing',{}).get('cik')
                        ==message.metadata.get('sec_filing',{}).get('cik')):
                    message=RawMessageInput.model_validate(saved)
                    hint=prior[4]
            legacy_known = None
            if targets and not prior and source.delivery_mode != "test":
                first = binding_for(targets[0][0])
                legacy_known = self.bus.known_published_article(first, message) if first else None
                if legacy_known:
                    old_key = legacy_known.metadata.get('live_article_key')
                    with self.bus._connect() as db:
                        saved = db.execute('SELECT input_ref,body_digest,material_hint,title,outcome FROM live_articles WHERE article_key=? AND state!=\'MERGED\'',
                                           (old_key,)).fetchone() if old_key else None
                    if saved:
                        key = old_key
                        prior = (saved[0], None, observed_at, saved[1], saved[2], saved[3], saved[4])
            if reason and not prior and not legacy_known and not recheck:
                continue  # The durable list/delta is proof enough for expired, never-admitted input.
            if ibkr_story and prior and not message.title and prior[5]:
                message = message.model_copy(update={'title': prior[5]})
                hint = update_hint(message)
            from .deduplication import stable_fields

            old_fields = (
                legacy_known.metadata.get("content_evidence", {}).get("input_fields", {})
                if legacy_known
                else {}
            )
            fields = stable_fields(message)
            legacy_changed = bool(
                legacy_known
                and (
                    dedup.identity_title(message) != dedup.identity_title(legacy_known)
                    or any(
                        fields.get(k) and fields[k] != old_fields.get(k)
                        for k in ("updated_at", "provider_version")
                    )
                )
            )
            if source.source_id == 'bloomberg_massive' and provider_alias and prior and prior[1] is None:
                # First native-id observation can reuse an old RSS URL owner, but
                # must not swallow a headline update merely because the origin is new.
                legacy_changed |= dedup.identity_title(message) != dedup.identity_title(
                    message.model_copy(update={'title': prior[5]}))
            if lane in {"http", "rss"} and prior and prior[1] is None:
                # Different list summaries/clocks are independent baselines,
                # not repeated BODY updates. Keep the original RSS origin; a
                # newer explicit publisher revision still upgrades a first HTTP
                # baseline, while an older sibling list cannot roll it back.
                updated = message.metadata.get("identity_evidence", {}).get("updated_at")
                try:
                    stamp = datetime.fromisoformat(str(updated).replace("Z", "+00:00"))
                    stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp
                    newer = stamp > datetime.fromisoformat(prior[2])
                except (ValueError,TypeError):
                    newer = False
                legacy_changed |= newer
            baseline = bootstrap
            ibkr_native = False
            ibkr_flash = message.metadata.get('ibkr_content_kind') == 'flash'
            if ibkr_story and (not prior or (hint != prior[4] and observed_at >= prior[2])):
                from doxagent.content_enrichment.native import native_article
                ibkr_native = native_article(message) is not None
                if ibkr_native and prior and ibkr_flash:
                    if prior[6] == 'FULL':
                        ibkr_native = False
                    else:
                        # Only a changing flash needs this read, never an unchanged poll.
                        saved_input = dedup.article_identity(RawMessageInput.model_validate(self.load(prior[0])), source.source_id)
                        if saved_input.metadata.get('ibkr_content_kind') == 'article' and saved_input.body:
                            ibkr_native = False
            if ibkr_story:
                legacy_changed = bool(prior and ibkr_native and hint != prior[4])
            if prior and (prior[1] is None or prior[1] == hint or observed_at < prior[2]
                          or (ibkr_story and not ibkr_native)):
                ref, refs = prior[0], set()
            else:
                ref, refs = self.put(message.model_dump(mode='json'))
            # Only validate a potential upgrade. Ordinary repeated list rows do
            # not parse native HTML or recheck complete results.
            native_upgrade = False
            if message.body and prior and not prior[3] and not ibkr_story:
                from doxagent.content_enrichment.native import native_article
                native_upgrade = native_article(message) is not None
                if native_upgrade and ref == prior[0]:
                    ref, refs = self.put(message.model_dump(mode='json'))
            if (legacy_changed or ibkr_native) and prior and ref == prior[0]:
                ref, refs = self.put(message.model_dump(mode='json'))
            if source.source_id == "yahoo_finance_news" and isinstance(
                message.metadata.get("_poll_bootstrap"), bool
            ):
                baseline = message.metadata["_poll_bootstrap"]
            if source.source_id == "sec_edgar" and targets:
                first = binding_for(targets[0][0])
                if first and message.published_at >= first.created_at:
                    baseline = False
            rows.append(
                dict(
                    key=key,
                    canonical=canonical,
                    hint=hint,
                    origin=origin,
                    provider_alias=provider_alias,
                    ref=ref,
                    refs=refs,
                    native_upgrade=native_upgrade,
                    native_post=source.source_id=="x_official_posts",
                    native_digest=sha256_text(canonical_json([message.title,message.body or ""])),
                    ibkr_story=bool(ibkr_story),
                    ibkr_native=ibkr_native,
                    ibkr_flash=ibkr_flash,
                    wire_legacy_keys=wire_legacy_keys,
                    source_id=source.source_id,
                    delivery_mode=source.delivery_mode,
                    url=message.url,
                    title=message.title or "",
                    observed=observed_at,
                    poll_due=message.metadata.get('pipeline_trace',{}).get('poll_due_at'),
                    first_seen=legacy_known.first_seen_at.isoformat()
                    if legacy_known
                    else observed_at,
                    legacy_body_key=legacy_known.metadata.get("article_body_result_key")
                    if legacy_known
                    else None,
                    kind="content_update" if legacy_changed else "new_article",
                    unit=unit,
                    targets=targets,
                    admission=context.model_dump_json(),
                    direct=not source.acquisition_mode.shared_distribution,
                    reason=reason if not legacy_known else None,
                    bootstrap=baseline,
                )
            )
        return rows

    def accept(self, rows, *, capture_id=None):
        from .wire_stories import WireBatch
        if isinstance(rows, WireBatch):
            with self.bus.atomic_intake() as db:
                if capture_id and db.execute('SELECT 1 FROM collection_acceptances WHERE capture_id=?',
                                              (capture_id,)).fetchone():
                    return []
                rows.commit(db)
                accepted = self.accept(list(rows), capture_id=capture_id)
            for history, item in rows.observations:
                history.remember(item)
            return accepted
        keys = []
        now = utc_now().isoformat()
        with self.bus.transaction() as db:
            if (
                capture_id
                and db.execute(
                    "SELECT 1 FROM collection_acceptances WHERE capture_id=?", (capture_id,)
                ).fetchone()
            ):
                return []
            for item in rows:
                key = item["key"]
                if item.get('provider_alias'):
                    # Two parallel captures may have prepared before either one
                    # committed. Resolve the publisher identity under the writer too.
                    alias = db.execute('SELECT article_key FROM live_origins WHERE origin_key=?',
                                       (item['provider_alias'],)).fetchone()
                    key = alias[0] if alias else key
                    alias_kind = 'bloomberg-id' if item['source_id'] == 'bloomberg_massive' else 'yahoo-uuid'
                    db.execute("INSERT OR IGNORE INTO live_origins VALUES(?,?,'resolved',?,'',?,'[]')",
                               (item['provider_alias'], key, alias_kind, item['first_seen']))
                if item.get("legacy_body_key") and item["legacy_body_key"] != key:
                    db.execute(
                        "INSERT OR IGNORE INTO live_origins VALUES(?,?,'resolved','legacy','',?,'[]')",
                        ("legacy_body:" + item["legacy_body_key"], key, item["first_seen"]),
                    )
                # A canonical reservation can have appeared since preparation.
                alias = db.execute('SELECT article_key FROM live_origins WHERE origin_key=?',
                                   ('canonical:' + item.get('canonical', item['key']),)).fetchone()
                key = alias[0] if alias else key
                old = db.execute(
                    "SELECT state,result_ref,material_hint,input_revision,material_observed_at,checked_at,body_digest,work_kind,next_check_at,outcome FROM live_articles "
                    "WHERE article_key=?",
                    (key,),
                ).fetchone()
                origin = db.execute(
                    "SELECT material_hint FROM live_origins WHERE origin_key=?", (item["origin"],)
                ).fetchone()
                changed = bool((item.get('native_upgrade') and old and not old['body_digest'])
                               or item.get('kind') == 'content_update') or bool(
                    old
                    and origin
                    and origin[0] != item["hint"]
                    and item["observed"] >= old["material_observed_at"]
                )
                if item.get('ibkr_story'):
                    changed = bool(old and item['ibkr_native'] and old['material_hint'] != item['hint']
                                   and item['observed'] >= old['material_observed_at']
                                   and not (item['ibkr_flash'] and old['outcome'] == 'FULL'))
                rejected = bool(item.get("reason"))
                baseline = bool(item["bootstrap"])
                if not old:
                    from urllib.parse import urlsplit

                    db.execute(
                        "INSERT INTO live_articles(article_key,source_id,url,publisher,material_hint,"
                        "first_seen_at,input_ref,state,due_at,title,material_observed_at,work_kind,delivery_mode,ready_since,first_task_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            key,
                            item["source_id"],
                            item["url"],
                            urlsplit(item["url"]).hostname or "",
                            item["hint"],
                            item["first_seen"],
                            item["ref"],
                            "NOT_APPLICABLE"
                            if (rejected or baseline) and not item.get("recheck")
                            else "FETCH_DUE",
                            item.get('body_due') or now,
                            item["title"],
                            item["observed"],
                            item["kind"],
                            item.get("delivery_mode", "production"),
                            now, now,
                        ),
                    )
                elif changed or (
                    old["state"] == "NOT_APPLICABLE"
                    and (item.get("recheck") or (not rejected and not baseline))
                ):
                    changed = True
                    # An updated listing is not a new first-download budget.
                    # Keep attempts/age until the first result actually exists.
                    pending_first = not old['result_ref'] and old['state'] != 'NOT_APPLICABLE'
                    reset = '' if pending_first else "recovery_wait_started_at=NULL,recovery_retry_count=0,attempt=0,fetch_round=0,execution_spent_ms=0,first_fetch_at=NULL,ready_since=NULL,attempts_json='[]',"
                    db.execute(
                        "UPDATE live_articles SET material_hint=?,input_ref=?,input_revision=input_revision+1,"
                        "source_id=?,state='FETCH_DUE',due_at=?,claim_token=NULL,lease_until=NULL," + reset + "title=CASE WHEN ? AND ?='' THEN title ELSE ? END,"
                        "url=CASE WHEN ? THEN ? ELSE url END,"
                        "work_kind=?,material_observed_at=?,first_task_at=CASE WHEN ? THEN first_task_at ELSE ? END WHERE article_key=?",
                        (
                            item["hint"],
                            item["ref"],
                            item["source_id"],
                            now,
                            int(item.get('ibkr_story', False)), item['title'],
                            item["title"],
                            int(item.get('native_upgrade', False)), item['url'],
                            'new_article' if pending_first else 'content_update',
                            item["observed"],
                            int(pending_first), now,
                            key,
                        ),
                    )
                if (not old or changed) and item["refs"]:
                    self._refs(db, "live_articles_input", key, item["refs"])
                db.execute("INSERT OR IGNORE INTO live_origins VALUES(?,?,'resolved','canonical','',?,'[]')",
                           ('canonical:' + item.get('canonical', key), key, item['first_seen']))
                for legacy_key in item.get('wire_legacy_keys', []):
                    db.execute("INSERT OR IGNORE INTO live_origins VALUES(?,?,'resolved','wire-legacy','',?,'[]')",
                               ('canonical:' + legacy_key, key, item['first_seen']))
                if not origin:
                    db.execute(
                        "INSERT INTO live_origins VALUES(?,?,?,?,?,?,?)",
                        (
                            item["origin"],
                            key,
                            item["source_id"],
                            item["unit"],
                            item["hint"],
                            item["observed"],
                            canonical_json(sorted({t[1] for t in item["targets"]})),
                        ),
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO live_origins VALUES(?,?,?,?,?,?,?)",
                        (
                            "canonical:" + key,
                            key,
                            "resolved",
                            item["unit"],
                            item["hint"],
                            item["observed"],
                            "[]",
                        ),
                    )
                elif changed:
                    db.execute(
                        "UPDATE live_origins SET material_hint=? WHERE origin_key=?",
                        (item["hint"], item["origin"]),
                    )
                if origin:
                    previous = db.execute(
                        "SELECT targets_json FROM live_origins WHERE origin_key=?",
                        (item["origin"],),
                    ).fetchone()[0]
                    targets = canonical_json(
                        sorted(set(json.loads(previous)) | {t[1] for t in item["targets"]})
                    )
                    if targets != previous:
                        db.execute(
                            "UPDATE live_origins SET targets_json=? WHERE origin_key=?",
                            (targets, item["origin"]),
                        )
                logical_targets = DispatchStore.article(db, key)
                if item.get('native_post') and not rejected and not baseline:
                    if not old or changed:
                        db.execute("UPDATE live_articles SET state='READY',outcome='NOT_APPLICABLE',"
                            "result_ref=input_ref,body_digest=?,revision=revision+1,checked_at=?,acquired_at=?,"
                            "claim_token=NULL,lease_until=NULL,next_check_at=NULL WHERE article_key=?",
                            (item['native_digest'],now,now,key))
                        self._refs(db,'live_articles_result',key,item['refs'])
                    for target_row in logical_targets.values():
                        if target_row['state'] in {'WAIT_BODY', 'PUBLISHED'}:
                            target_row['state'] = 'PENDING'
                binding_ids = {r['binding_id'] for r in logical_targets.values()}
                enabled_bindings = {r[0] for r in db.execute(
                    "SELECT binding_id FROM ticker_source_bindings WHERE enabled=1 AND tombstoned_at IS NULL "
                    "AND binding_id IN (SELECT value FROM json_each(?))", (canonical_json(list(binding_ids)),))}
                for binding_id, ticker, terms_revision in item['targets']:
                    state = ('ADMISSION_REJECTED' if rejected else 'SUPPRESSED' if baseline else
                        'PENDING' if item.get('native_post') or (old and old['result_ref'] and not changed and not (
                            old['state'] in {'FETCH_DUE', 'FETCHING'} and old['work_kind'] == 'content_update')) else 'WAIT_BODY')
                    incoming = dict(article_key=key, ticker=ticker, source_id=item['source_id'], binding_id=binding_id,
                        terms_revision=terms_revision, admission_json=item['admission'], bootstrap=int(item['bootstrap']),
                        state=state, due_at=now, created_at=now,
                        first_discovered_at=item['observed'] if not baseline and not rejected else None,
                        first_poll_due_at=item.get('poll_due') if not baseline and not rejected else None)
                    previous = logical_targets.get(ticker)
                    logical_targets[ticker] = accept_target(previous, incoming, direct=item['direct'],
                        old_binding_enabled=bool(previous and previous['binding_id'] in enabled_bindings))
                DispatchStore.save(db, key, logical_targets)
                keys.append("live:" + key)
            if capture_id:
                db.execute("INSERT INTO collection_acceptances VALUES(?,?)", (capture_id, now))
        return keys

    def claim_candidates(self, *, limit, background=False):
        if background:
            return []
        stamp = utc_now().isoformat()
        with self.bus._connect() as db:
            publishers = db.execute("SELECT publisher,min(due_at) first_due,"
                "min(coalesce(ready_since,first_seen_at)) first_ready FROM live_articles "
                "WHERE state='FETCH_DUE' AND due_at<=? AND work_kind IN ('new_article','content_update') "
                "GROUP BY publisher ORDER BY min(delivery_mode='test'),max(source_id='corporate_ir_press_releases') DESC,"
                "first_ready,first_due LIMIT 64", (stamp,)).fetchall()
            round_number = getattr(self, '_publisher_round', 0)
            self._publisher_round = round_number + 1
            if publishers:
                offset = round_number % len(publishers)
                publishers = publishers[offset:] + publishers[:offset]
            rows = []
            for publisher in publishers:
                # Rotate groups for fairness, without leaving materializers
                # idle when all current articles share an input hostname.
                share = max(1, (limit + len(publishers)-1)//len(publishers))
                available = min(limit-len(rows), share)
                if available:
                    rows += db.execute("SELECT article_key,input_revision FROM live_articles "
                        "WHERE state='FETCH_DUE' AND publisher=? AND due_at<=? "
                        "AND work_kind IN ('new_article','content_update') ORDER BY (delivery_mode='test'),"
                        "(source_id='corporate_ir_press_releases') DESC,coalesce(ready_since,first_seen_at),due_at LIMIT ?",
                        (publisher[0],stamp,available)).fetchall()
                if len(rows) >= limit:
                    break
            if len(rows) < limit:
                rows += db.execute("SELECT article_key,input_revision FROM live_articles WHERE state='FETCHING' "
                    "AND lease_until<=? AND work_kind IN ('new_article','content_update') ORDER BY lease_until LIMIT ?",
                    (stamp,limit-len(rows))).fetchall()
        return [(r[0],r[1]) for r in rows]

    def claim(self, *, limit, background=False, candidates=None):
        now = utc_now()
        stamp = now.isoformat()
        claimed = []
        rows = self.claim_candidates(limit=limit, background=background) if candidates is None else candidates
        if not rows:
            return []
        with self.bus.transaction() as db:
            current_rows = {r['article_key']:r for r in db.execute(
                'SELECT delivery_mode,publisher,work_kind,state,execution_spent_ms,budget_checkpoint,article_key FROM live_articles WHERE article_key IN (SELECT value FROM json_each(?))',
                (canonical_json([r[0] for r in rows]),))}
            test_active = db.execute("SELECT count(*) FROM live_articles WHERE delivery_mode='test' AND state='FETCHING' AND lease_until>?", (stamp,)).fetchone()[0] if any(r['delivery_mode']=='test' for r in current_rows.values()) else 0
            for row in rows:
                current = current_rows.get(row[0])
                if not current or current[2] in {'recheck', 'capability_resume'}:
                    continue
                mode = current[0]
                if mode == 'test' and test_active:
                    continue
                if mode == 'test':
                    publisher = current['publisher']
                    failures = db.execute("SELECT outcome,checked_at,last_error FROM live_articles WHERE delivery_mode='test' "
                        "AND publisher=? AND state='READY' AND checked_at>? ORDER BY checked_at DESC LIMIT 3",
                        (publisher,(now-timedelta(minutes=5)).isoformat())).fetchall()
                    if len(failures)==3 and all(r[0]=='UNAVAILABLE' or r[2]=='subscription_required' for r in failures):
                        # Keep discovery and pending bodies, without inventing a failed
                        # attempt for every article behind the same access wall.
                        retry=(datetime.fromisoformat(failures[0][1])+timedelta(minutes=5)).isoformat()
                        db.execute("UPDATE live_articles SET due_at=?,last_error='test_publisher_cooldown' "
                            "WHERE article_key=? AND state='FETCH_DUE'",(retry,row[0]))
                        continue
                previous = current
                if previous['state'] == 'FETCHING' and previous['budget_checkpoint']:
                    from doxagent.content_enrichment.budget import recovery_spent
                    spent = recovery_spent(previous['execution_spent_ms'],json.loads(previous['budget_checkpoint']))
                    db.execute('UPDATE live_articles SET execution_spent_ms=?,budget_checkpoint=NULL WHERE article_key=?', (spent,row[0]))
                token = new_id("live-fetch")
                updated = db.execute(
                    "UPDATE live_articles SET state='FETCHING',claim_token=?,lease_until=?,"
                    "initial_task_at=CASE WHEN initial_result_at IS NULL AND work_kind='new_article' THEN coalesce(initial_task_at,first_task_at,ready_since) ELSE initial_task_at END,"
                    "initial_fetch_at=CASE WHEN initial_result_at IS NULL AND work_kind='new_article' THEN coalesce(initial_fetch_at,?) ELSE initial_fetch_at END,"
                    "attempt=attempt+1,ready_since=coalesce(ready_since,first_fetch_at,?),first_fetch_at=coalesce(first_fetch_at,?) WHERE article_key=? "
                    "AND ((state='FETCH_DUE' AND due_at<=?) OR (state='FETCHING' AND lease_until<=?)) "
                    "RETURNING input_revision",
                    (token, (now + timedelta(seconds=60)).isoformat(), stamp, stamp, stamp, row[0], stamp, stamp),
                ).fetchone()
                if updated:
                    claimed.append((row[0], updated[0], token))
                    test_active += int(mode == "test")
        return claimed

    def get(self, key):
        with self.bus._connect() as db:
            row = db.execute("SELECT * FROM live_articles WHERE article_key=?", (key,)).fetchone()
        return dict(row) if row else None

    def adopt_first_seen(self, key, observed):
        with self.bus.transaction() as db:
            db.execute(
                "UPDATE live_articles SET first_seen_at=? WHERE article_key=? AND first_seen_at>?",
                (observed, key, observed),
            )

    def renew(self, key, token, *, execution_spent_ms=None, budget_checkpoint=None, fetch_round=None):
        with self.bus.transaction() as db:
            if not db.execute(
                "UPDATE live_articles SET lease_until=?,execution_spent_ms=max(execution_spent_ms,coalesce(?,execution_spent_ms)),budget_checkpoint=?,fetch_round=max(fetch_round,coalesce(?,fetch_round)) WHERE article_key=? "
                "AND claim_token=? AND state='FETCHING'",
                ((utc_now() + timedelta(seconds=60)).isoformat(), execution_spent_ms, canonical_json(budget_checkpoint) if budget_checkpoint else None, fetch_round, key, token),
            ).rowcount:
                raise RuntimeError("enrichment_lease_lost")

    def defer(self, job):
        key = job.article_id
        attempts = [
            {
                k: a.get(k)
                for k in ("phase", "reason", "latency_ms", "status_code", "retry_after_seconds", "request_started_at")
                if a.get(k) is not None
            }
            for a in job.prior_attempts[-4:]
        ]
        with self.bus.transaction() as db:
            sent=min((a['request_started_at'] for a in job.prior_attempts if a.get('request_started_at')),default=None)
            if sent and job.work_kind=='new_article':
                db.execute("UPDATE live_articles SET initial_request_at=coalesce(initial_request_at,?) "
                    "WHERE article_key=? AND claim_token=?",(sent,key,job.claim_token))
            db.execute(
                "UPDATE live_articles SET state='FETCH_DUE',due_at=?,claim_token=NULL,lease_until=NULL,"
                "last_error=?,attempt=?,attempts_json=?,fetch_round=?,execution_spent_ms=?,"
                "recovery_wait_started_at=?,recovery_retry_count=?,"
                "admission_deferrals=admission_deferrals+?,admission_wait_ms=admission_wait_ms+? WHERE article_key=? AND claim_token=?",
                (
                    job.not_before.isoformat(),
                    "awaiting_capability" if job.attempt_count == 0 else "retry",
                    job.attempt_count,
                    canonical_json(attempts),
                    job.fetch_round,
                    job.execution_spent_ms,
                    job.recovery_wait_started_at.isoformat() if job.recovery_wait_started_at else None,
                    job.recovery_retry_count,
                    int(bool(attempts) and attempts[-1].get("reason")=="site_budget_deferred"),
                    (int(attempts[-1].get("latency_ms",0)) + max(0,int((job.not_before-utc_now()).total_seconds()*1000))) if attempts and attempts[-1].get("reason")=="site_budget_deferred" else 0,
                    key,
                    job.claim_token,
                ),
            )

    def prepare_result(self, job, message, *, outcome=None):
        from doxagent.content_enrichment.publisher_cleanup import clean_message
        message = clean_message(message)
        message = message.model_copy(update={"metadata": {**message.metadata, "_delivery_mode": job.source.delivery_mode}})
        meta = message.metadata.get("media_enrichment", {})
        if job.source.source_id=='bloomberg_massive':
            from .newswire_sources import bloomberg_body_limitation
            limitation=bloomberg_body_limitation(message.url)
            if limitation:
                # Cached media descriptions / gated newsletter previews remain partial.
                meta={**meta,'succeeded':False,'outcome':'PARTIAL','reason_code':limitation}
                message=message.model_copy(update={'metadata':{**message.metadata,'media_enrichment':meta}})
        native_only = job.source.content_enrichment_mode.value == "skip" or message.metadata.get(
            "body_not_applicable"
        )
        success = bool(
            native_only or (meta.get("succeeded") and meta.get("outcome") in {"FULL", "SHORT_FULL"})
        )
        from .deduplication import text
        from .deduplication import full_fingerprint
        fingerprint = full_fingerprint(message.body, message.title) if success else None
        message = message.model_copy(update={'metadata': {**message.metadata,
            'v2_body_completion': {**message.metadata.get('v2_body_completion', {}),
                                  'body_fingerprint': fingerprint}}})

        # Publication revisions include material title corrections as well as
        # body changes; a body-only digest would silently lose headline fixes.
        previous = self.get(job.article_id)
        unchanged = (success and meta.get('http_not_modified') and previous
                     and previous['body_digest'] and text(message.title)==text(previous['title']))
        digest = previous['body_digest'] if unchanged else (
            sha256_text(canonical_json([text(message.title), text(message.body or "")]))
            if success
            else None
        )
        reuse_ref = bool(
            previous
            and previous["result_ref"]
            and previous["body_digest"]
            and (not success or digest == previous["body_digest"])
        )
        discard_ref = None
        if reuse_ref and job.source.source_id in RELEASE_SOURCES:
            # Equal text can acquire verification without changing its digest.
            prior = job.result.get("live_revalidation")
            media = (prior["diagnostics"] if prior else
                     self.load(previous["result_ref"]).get("metadata", {}).get("media_enrichment", {}))
            if not verified_release(media):
                reuse_ref = False
                if not success:
                    discard_ref = previous["result_ref"]
        if reuse_ref:
            ref, refs = previous["result_ref"], set()
        else:
            ref, refs = self.put(message.model_dump(mode="json"))
        value = dict(
            key=job.article_id,
            token=job.claim_token,
            input_revision=job.provider_raw_hash,
            processing_started_at=job.first_task_at.isoformat() if job.first_task_at else None,
            ref=ref,
            refs=sorted(refs),
            success=success,
            outcome=meta.get("outcome", "UNAVAILABLE"),
            error=meta.get("reason_code") or meta.get("reason"),
            digest=digest,
            reuse_ref=reuse_ref,
            validators=meta.get("validators", {}),
            canonical=article_key(message, job.source.source_id),
            url=message.url,
            acquired=meta.get("body_acquired_at") or utc_now().isoformat(),
            checked=utc_now().isoformat(),
            work_kind=job.work_kind,
            initial_request_at=min((a['request_started_at'] for a in meta.get('attempts',[]) if a.get('request_started_at')),default=None),
            fetch_round=job.fetch_round,
            execution_spent_ms=job.execution_spent_ms,
            initial=bool(previous and not previous['result_ref']),
            capability_retry_at=meta.get('capability_retry_at'),
        )
        completion = message.metadata.get("v2_body_completion", {})
        value.update(
            result_id=job.claim_token,
            network=bool(completion.get("network_attempted")),
            reused=bool(completion.get("reused_from_execution_id")),
        )
        if discard_ref:
            value["discard_ref"] = discard_ref
        if outcome and value["network"]:
            value["site_outcome"] = outcome
        if job.source.content_enrichment_mode.value == "skip" or message.metadata.get(
            "body_not_applicable"
        ):
            value["outcome"] = "NOT_APPLICABLE"
        self.spool.mkdir(parents=True, exist_ok=True)
        path = self.spool / f"{job.article_id}.{job.claim_token}.json"
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(canonical_json(value))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        value["spool_path"] = str(path)
        return value

    def commit_result(self, value, *, token=None):
        key = value["key"]
        now = utc_now()
        stamp = now.isoformat()
        with self.bus.transaction() as db:
            current = db.execute(
                "SELECT input_revision,claim_token,body_digest,result_ref,first_seen_at,last_result_id,state,acquired_at,work_kind "
                "FROM live_articles WHERE article_key=?",
                (key,),
            ).fetchone()
            if not current or str(current[0]) != str(value["input_revision"]):
                return False
            if current[5] == value["result_id"]:
                return True
            if current[1] != (token or value["token"]):
                raise RuntimeError("enrichment_lease_lost")
            alias = db.execute(
                "SELECT article_key FROM live_origins WHERE origin_key=?",
                ("canonical:" + value["canonical"],),
            ).fetchone()
            preserve_owner = False
            if alias and alias[0] != key:
                target = alias[0]
                DispatchStore.merge(db, key, target)
                self._merge_initial(db, key, target)
                db.execute(
                    "UPDATE live_origins SET article_key=? WHERE article_key=?", (target, key)
                )
                db.execute(
                    "UPDATE live_articles SET state='MERGED',outcome='NOT_APPLICABLE',claim_token=NULL,"
                    "lease_until=NULL,next_check_at=NULL,last_error=?,last_result_id=? WHERE article_key=?",
                    (target, value["result_id"], key),
                )
                db.execute(
                    "UPDATE live_articles SET first_seen_at=min(first_seen_at,?) WHERE article_key=?",
                    (current[4], target),
                )
                db.execute(
                    "UPDATE live_articles SET last_error=? WHERE state='MERGED' AND last_error=?",
                    (target, key),
                )
                key = target
                current = db.execute(
                    "SELECT input_revision,claim_token,body_digest,result_ref,first_seen_at,last_result_id,state,acquired_at,work_kind "
                    "FROM live_articles WHERE article_key=?",
                    (key,),
                ).fetchone()
                preserve_owner = current["state"] == "FETCHING" or (
                    current["state"] == "FETCH_DUE" and current["work_kind"] == "content_update"
                )
            # Only retire the unverified result read by this exact execution.
            discard = bool(value.get("discard_ref") and value["discard_ref"] == current[3]
                           and key == value["key"] and not preserve_owner)
            # Failure cannot replace an already complete body with a summary.
            usable = not (preserve_owner and current["work_kind"] == "content_update") and (
                (
                    value["success"]
                    and not (current["acquired_at"] and current["acquired_at"] > value["acquired"])
                )
                or not current[3] or discard
            )
            if usable and not value.get("reuse_ref"):
                self._refs(db, "live_articles_result", key, value["refs"])
            changed = bool(usable and value["success"] and value["digest"] != current[2])
            check = None
            initial = bool(value.get('initial', value.get('work_kind') == 'new_article')) and not current['result_ref']
            db.execute(
                "UPDATE live_articles SET state=CASE WHEN ? THEN state ELSE 'READY' END,"
                "claim_token=CASE WHEN ? THEN claim_token ELSE NULL END,lease_until=CASE WHEN ? THEN lease_until ELSE NULL END,"
                "result_ref=CASE WHEN ? THEN ? ELSE result_ref END,outcome=CASE WHEN ? THEN ? ELSE outcome END,"
                "body_digest=CASE WHEN ? THEN NULL WHEN ? THEN coalesce(?,body_digest) ELSE body_digest END,acquired_at=CASE WHEN ? THEN ? ELSE acquired_at END,"
                "processing_started_at=CASE WHEN ? THEN ? ELSE processing_started_at END,"
                "processing_input_revision=CASE WHEN ? THEN ? ELSE processing_input_revision END,"
                "checked_at=?,revision=revision+?,last_error=?,next_check_at=?,url=CASE WHEN ? THEN ? ELSE url END,last_result_id=?,"
                "fetch_total=fetch_total+?,full_total=full_total+?,cache_total=cache_total+?,"
                "validators_json=CASE WHEN ? THEN ? ELSE validators_json END,"
                "execution_spent_ms=CASE WHEN ? THEN execution_spent_ms ELSE ? END,"
                "initial_request_at=CASE WHEN ? THEN coalesce(initial_request_at,?) ELSE initial_request_at END,"
                "initial_result_at=CASE WHEN ? THEN coalesce(initial_result_at,?) ELSE initial_result_at END,"
                "initial_outcome=CASE WHEN ? THEN coalesce(initial_outcome,?) ELSE initial_outcome END WHERE article_key=?",
                (
                    int(preserve_owner),
                    int(preserve_owner),
                    int(preserve_owner),
                    int(usable),
                    value["ref"],
                    int(usable),
                    value["outcome"],
                    int(discard), int(usable),
                    value["digest"],
                    int(changed),
                    value["acquired"],
                    int(usable),value.get("processing_started_at"),int(usable),value["input_revision"],
                    stamp,
                    int(changed),
                    value["error"],
                    check,
                    int(value["success"] and usable),
                    value["url"],
                    value["result_id"],
                    max(value.get('fetch_round',0),int(value["network"])),
                    int(value["success"] and value["network"]),
                    int(value["reused"]),
                    int(value["success"] and usable),
                    canonical_json(value.get("validators", {})),
                    int(preserve_owner), value.get('execution_spent_ms', 0),
                    int(initial),value.get('initial_request_at'),
                    int(initial),value['checked'],
                    int(initial),value['outcome'],
                    key,
                ),
            )
            # Resolving the article locator and obtaining FULL are different
            # facts. A failed fetch still shares its proven canonical owner.
            db.execute(
                "INSERT OR IGNORE INTO live_origins VALUES(?,?,?,?,?,?,?)",
                ("canonical:" + value["canonical"], key, "resolved", "canonical", "", current[4], "[]"))
            if not preserve_owner or usable:
                logical = DispatchStore.article(db, key)
                for target_row in logical.values():
                    if target_row['state'] == 'WAIT_BODY' or (changed and target_row['state'] in {
                            'PUBLISHED', 'TEST_PUBLISHED', 'TEST_DUPLICATE', 'IRRELEVANT', 'NO_PUBLIC_BODY', 'DEDUPLICATED'}):
                        target_row.update(state='PENDING', due_at=stamp)
                DispatchStore.save(db, key, logical)
            if value.get("site_outcome"):
                payload = value["site_outcome"]
                db.execute(
                    "INSERT OR IGNORE INTO site_strategy_result_outbox(outbox_id,kind,status,attempts,next_attempt_at,created_at,payload_json) VALUES(?,'body','PENDING',0,?,?,?)",
                    (payload["execution_id"], stamp, stamp, canonical_json(payload)),
                )
        return True

    def pending_spool(self, key):
        if not self.spool.exists():
            return []
        from itertools import islice

        if key:
            paths=list(islice(self.spool.glob(key+'.*.json'),32))
        else:
            if self._spool_iterator is None:
                self._spool_iterator=iter(self.spool.glob('*.json'))
            paths=list(islice(self._spool_iterator,32))
            if len(paths)<32:self._spool_iterator=None
        values=[]
        for path in paths:
            try:values.append(json.loads(path.read_text(encoding='utf-8'))|{'spool_path':str(path)})
            except FileNotFoundError:pass  # A targeted local commit already removed it.
        return values

    def retire_acceptances(self):
        cutoff = (utc_now() - timedelta(hours=48)).isoformat()
        with self.bus._connect() as db:
            keys = [
                r[0]
                for r in db.execute(
                    "SELECT capture_id FROM collection_acceptances WHERE accepted_at<? "
                    "ORDER BY accepted_at LIMIT 128",
                    (cutoff,),
                )
            ]
        if not keys:
            return 0
        with self.bus.transaction() as db:
            db.executemany(
                "DELETE FROM collection_acceptances WHERE capture_id=?", [(k,) for k in keys]
            )
        return len(keys)

    def deliveries(self, state="PENDING", *, limit=32, old_only=False, exclude_articles=()):
        exclude_articles = tuple(dict.fromkeys(exclude_articles))
        exclusion = (' AND a.article_key NOT IN (' + ','.join('?' for _ in exclude_articles) + ') ') if exclude_articles else ''
        now = utc_now()
        recent = (now - timedelta(minutes=30)).isoformat()
        with self.bus._connect() as db:
            rows = db.execute(
                "SELECT d.*,a.result_ref,a.input_ref,a.body_digest,a.revision,a.first_seen_at,a.delivery_mode,"
                "(a.first_seen_at>=? OR a.work_kind='content_update') foreground "
                "FROM live_deliveries d JOIN live_articles a USING(article_key) "
                "WHERE d.state=? AND d.due_at<=? AND a.result_ref IS NOT NULL "
                + exclusion + (
                    "ORDER BY d.due_at,d.article_key LIMIT ?"
                    if old_only
                    else "ORDER BY (a.delivery_mode='test'),foreground DESC,d.due_at,d.article_key,d.ticker LIMIT ?"
                ),
                (recent, state, now.isoformat(), *exclude_articles, limit),
            ).fetchall()
        result = [dict(r) for r in rows]
        if state == 'PENDING':
            with self.bus._connect() as db:
                batches = db.execute('SELECT b.article_key FROM live_dispatch_batches b '
                    'JOIN live_articles a USING(article_key) WHERE b.ready_at IS NOT NULL AND b.ready_at<=? '
                    + exclusion + ('ORDER BY b.ready_at,b.article_key LIMIT ?' if old_only else
                       "ORDER BY (a.delivery_mode='test'),(a.first_seen_at>=? OR a.work_kind='content_update') DESC,b.ready_at,b.article_key LIMIT ?"),
                    (now.isoformat(),*exclude_articles,limit) if old_only else (now.isoformat(),*exclude_articles,recent,limit)).fetchall()
                for batch in batches:
                    article = db.execute('SELECT * FROM live_articles WHERE article_key=?', (batch[0],)).fetchone()
                    if not article or not article['result_ref']:
                        continue
                    for target in DispatchStore.pending(db, batch[0]).values():
                        if target['state'] != state or target['due_at'] > now.isoformat():
                            continue
                        result.append(dict(target, result_ref=article['result_ref'], input_ref=article['input_ref'],
                            body_digest=article['body_digest'], revision=article['revision'], first_seen_at=article['first_seen_at'],
                            delivery_mode=article['delivery_mode'], foreground=int(article['first_seen_at'] >= recent or article['work_kind'] == 'content_update')))
                    if len(result) >= limit * 2:
                        break
        if old_only:
            result.sort(key=lambda r: (r['due_at'], r['article_key'], r['ticker']))
        else:
            result.sort(key=lambda r: (r['delivery_mode'] == 'test', -r['foreground'], r['due_at'], r['article_key'], r['ticker']))
        return result[:limit]

    def refresh_decisions(self, *, restarted=False):
        """Configuration repair resumes local decisions, never BODY downloads."""
        with self.bus.transaction() as db:
            return db.execute(
                "UPDATE live_deliveries SET state='PENDING',due_at=?,last_error=NULL "
                "WHERE rowid IN (SELECT d.rowid FROM live_deliveries d "
                "JOIN ticker_source_bindings b ON b.binding_id=d.binding_id "
                "LEFT JOIN ticker_monitoring_terms t ON t.ticker=d.ticker "
                "JOIN live_articles a ON a.article_key=d.article_key "
                "WHERE d.state IN ('CONFIG_INCOMPLETE','CANCELLED') AND b.enabled=1 AND b.tombstoned_at IS NULL "
                "AND a.result_ref IS NOT NULL AND (? OR d.state='CANCELLED' OR t.current_revision!=d.terms_revision) LIMIT 2048)",
                (utc_now().isoformat(), int(restarted)),
            ).rowcount

    def decisions(self, values):
        grouped, results = {}, []
        with self.bus.transaction() as db:
            for row, state, kwargs in values:
                key = row['article_key']
                hot = db.execute('SELECT * FROM live_deliveries WHERE article_key=? AND ticker=?', (key, row['ticker'])).fetchone()
                hot_only = bool(hot and state not in {'IRRELEVANT', 'NO_PUBLIC_BODY', 'DEDUPLICATED'})
                if hot_only:
                    current = dict(hot)
                else:
                    if key not in grouped:
                        grouped[key] = DispatchStore.article(db, key)
                    current = grouped[key].get(row['ticker'])
                article = db.execute('SELECT revision,result_ref FROM live_articles WHERE article_key=?', (key,)).fetchone()
                term = db.execute('SELECT current_revision FROM ticker_monitoring_terms WHERE ticker=?', (row['ticker'],)).fetchone()
                valid = bool(current and current['binding_id'] == row['binding_id']
                    and current['state'] in {'PENDING', 'WAIT_BODY', 'L2_DUE'} and article
                    and article[0] == row['revision'] and article[1] == row['result_ref']
                    and (term is None or term[0] == row['terms_revision']))
                results.append(valid)
                if not valid:
                    continue
                retry = kwargs.get('retry', False)
                current.update(state=state, regex_result=kwargs.get('regex'), jev_result=kwargs.get('score'),
                    last_error=kwargs.get('error'), decision_digest=row['body_digest'], terms_revision=row['terms_revision'],
                    due_at=kwargs.get("retry_at") or (utc_now()+timedelta(seconds=5 if retry else 0)).isoformat())
                if state not in {'PENDING', 'L2_DUE'} and not retry:
                    current['initial_decision_at'] = current.get('initial_decision_at') or utc_now().isoformat()
                    current['initial_decision'] = current.get('initial_decision') or state
                if hot_only:
                    DispatchStore.hot(db, current)
                    if key in grouped:
                        grouped[key][row['ticker']] = current
                row.update(regex_result=kwargs.get('regex'), jev_result=kwargs.get('score'), decision_digest=row['body_digest'])
            for key, logical in grouped.items():
                DispatchStore.save(db, key, logical)
        return results

    def decision(self, row, state, **kwargs):
        return self.decisions([(row, state, kwargs)])[0]

    def pending_ids(self, ids):
        requests = [
            (v, *v.removeprefix("live:").partition(":")[::2]) for v in ids if v.startswith("live:")
        ]
        keys = [r[1] for r in requests]
        if not keys:
            return []
        with self.bus._connect() as db:
            aliases = dict(
                db.execute(
                    "SELECT article_key,last_error FROM live_articles WHERE state='MERGED' AND article_key IN "
                    "(SELECT value FROM json_each(?))",
                    (json.dumps(keys),),
                )
            )
            keys = [aliases.get(k, k) for k in keys]
            body = {
                r[0]
                for r in db.execute(
                    "SELECT article_key FROM live_articles WHERE article_key IN "
                    "(SELECT value FROM json_each(?)) AND state IN ('FETCH_DUE','FETCHING','COMMIT_DUE')",
                    (json.dumps(keys),),
                )
            }
            deliveries = list(
                db.execute(
                    "SELECT article_key,ticker FROM live_deliveries WHERE article_key IN "
                    "(SELECT value FROM json_each(?)) AND state IN ('WAIT_BODY','PENDING','L2_DUE')",
                    (json.dumps(keys),),
                )
            )
        with self.bus._connect() as db:
            for key in keys:
                deliveries.extend((key, t) for t, value in DispatchStore.article(db, key).items()
                                  if value['state'] in {'WAIT_BODY', 'PENDING', 'L2_DUE'})
        pending = set(map(tuple, deliveries))
        any_delivery = {r[0] for r in deliveries}
        return [
            identity
            for identity, key, ticker in requests
            if (target := aliases.get(key, key)) in body
            or ((target, ticker) in pending if ticker else target in any_delivery)
        ]

    def failures_for_work(self, ids):
        """Terminal failures remain in CLOSED_SWEEP coverage, never vanish as settled work."""
        requests = [
            (v, *v.removeprefix("live:").partition(":")[::2]) for v in ids if v.startswith("live:")
        ]
        if not requests:
            return []
        with self.bus._connect() as db:
            aliases = dict(
                db.execute(
                    "SELECT article_key,last_error FROM live_articles WHERE state='MERGED' "
                    "AND article_key IN (SELECT value FROM json_each(?))",
                    (json.dumps([r[1] for r in requests]),),
                )
            )
            rows = {
                (r[0], r[1])
                for r in db.execute(
                    "SELECT article_key,ticker FROM live_deliveries WHERE article_key IN "
                    "(SELECT value FROM json_each(?)) AND state IN ('CONFIG_INCOMPLETE','NO_PUBLIC_BODY','FAILED')",
                    (json.dumps([aliases.get(r[1], r[1]) for r in requests]),),
                )
            }
        with self.bus._connect() as db:
            for key in {aliases.get(r[1], r[1]) for r in requests}:
                rows.update((key, t) for t, value in DispatchStore.article(db, key).items()
                            if value['state'] in {'CONFIG_INCOMPLETE', 'NO_PUBLIC_BODY', 'FAILED'})
        return [
            v
            for v, key, ticker in requests
            if (
                (aliases.get(key, key), ticker) in rows
                if ticker
                else any(k == aliases.get(key, key) for k, _ in rows)
            )
        ]

    def reserve_resolved(self, job, final_message, *, join_failure=False):
        """One canonical reservation before downloading; join an existing owner."""
        final_message = final_message.model_copy(update={"metadata": {**final_message.metadata, "_delivery_mode": job.source.delivery_mode}})
        canonical = article_key(final_message, job.source.source_id)
        key = job.article_id
        stamp = utc_now().isoformat()
        with self.bus.transaction() as db:
            current = db.execute(
                "SELECT claim_token,first_seen_at FROM live_articles WHERE article_key=?", (key,)
            ).fetchone()
            if not current or current[0] != job.claim_token:
                raise RuntimeError("enrichment_lease_lost")
            alias = db.execute(
                "SELECT article_key FROM live_origins WHERE origin_key=?",
                ("canonical:" + canonical,),
            ).fetchone()
            target = alias[0] if alias else canonical
            exists = db.execute(
                "SELECT result_ref,body_digest FROM live_articles WHERE article_key=?", (target,)
            ).fetchone()
            if not exists or target == key:
                db.execute(
                    "INSERT OR IGNORE INTO live_origins VALUES(?,?,'resolved','canonical','',?,'[]')",
                    ("canonical:" + canonical, key, current[1]),
                )
                return False
            if exists[0] and not exists[1] and not join_failure:
                # An honest prior failure is not a reusable body. Let this new
                # discovery finish its bounded attempt; commit_result joins the
                # result (including failure) back into the same owner.
                return False
            DispatchStore.merge(db, key, target)
            self._merge_initial(db, key, target)
            db.execute("UPDATE live_origins SET article_key=? WHERE article_key=?", (target, key))
            db.execute(
                "INSERT OR IGNORE INTO live_origins VALUES(?,?,'resolved','canonical','',?,'[]')",
                ("canonical:" + key, target, current[1]),
            )
            db.execute(
                "UPDATE live_articles SET state='MERGED',outcome='NOT_APPLICABLE',claim_token=NULL,"
                "lease_until=NULL,next_check_at=NULL,last_error=? WHERE article_key=?",
                (target, key),
            )
            db.execute(
                "UPDATE live_articles SET last_error=? WHERE state='MERGED' AND last_error=?",
                (target, key),
            )
            db.execute(
                "UPDATE live_articles SET first_seen_at=min(first_seen_at,?) WHERE article_key=?",
                (current[1], target),
            )
            if exists[0]:
                logical = DispatchStore.article(db, target)
                for target_row in logical.values():
                    if target_row['state'] == 'WAIT_BODY':
                        target_row.update(state='PENDING', due_at=stamp)
                DispatchStore.save(db, target, logical)
        return True

    @staticmethod
    def _merge_initial(db,source,target):
        recovery=db.execute('SELECT recovery_wait_started_at,recovery_retry_count FROM live_articles WHERE article_key=?',(source,)).fetchone()
        if recovery and recovery[0]:
            db.execute('UPDATE live_articles SET recovery_wait_started_at=CASE WHEN recovery_wait_started_at IS NULL OR recovery_wait_started_at>? THEN ? ELSE recovery_wait_started_at END,recovery_retry_count=max(recovery_retry_count,?) WHERE article_key=?',
                (recovery[0],recovery[0],recovery[1],target))
        old=db.execute('SELECT initial_task_at,initial_fetch_at,initial_request_at,initial_result_at,initial_outcome FROM live_articles WHERE article_key=?',(source,)).fetchone()
        if old and old[3]:
            db.execute('UPDATE live_articles SET initial_task_at=?,initial_fetch_at=?,initial_request_at=?,initial_result_at=?,initial_outcome=? WHERE article_key=? AND (initial_result_at IS NULL OR initial_result_at>?)',(*old,target,old[3]))

    def prepare_publication(self, bus, row, source, binding, message):
        with self.bus.connection_scope(readonly=True):
            return self._prepare_publication(bus, row, source, binding, message)

    def _prepare_publication(self, bus, row, source, binding, message):
        """All models, full reads and Native publication happen before BEGIN."""
        from doxagent.v2_control.mirror import state_in

        from .schema import IngestResult, RawProcessingStatus, StreamItem, StreamMember

        if row.get("delivery_mode") == "test":
            from .test_delivery import prepare
            return prepare(self, bus, row, source, binding, message)
        key, ticker = row["article_key"], row["ticker"]
        lookup_fingerprint = message.metadata.get('v2_body_completion', {}).get('body_fingerprint')
        checked = set()
        cached_lookup = row.pop('_publication_lookup', None)
        if cached_lookup is not None:
            known, checked = cached_lookup
        elif row['raw_id']:
            known = self.bus.get_raw(row['raw_id'])
        else:
            known, checked = self.bus.publication_match(binding, message, fingerprint=lookup_fingerprint)
        from .schema import RawMessageInput

        original_input = RawMessageInput.model_validate(self.load(row["input_ref"]))
        original = message.model_copy(
            update={
                "admission_context": AdmissionContext.model_validate_json(row["admission_json"])
            }
        )
        raw = bus.prepare_raw_message(
            source=source,
            binding=binding,
            message=original,
            bootstrap=bool(row["bootstrap"]),
            collected_at=datetime.fromisoformat(row["first_seen_at"]),
            trusted_enrichment=True,
            enrichment_input=original_input,
            first_seen_resolved=True,
            published_article_update=bool(known), record_rejection=False,
        )
        if isinstance(raw, IngestResult):
            return {"rejected": raw.error_code, "row": row, "rejected_input": original}
        from .deduplication import aliases
        incoming_aliases = aliases(raw)
        fingerprint = raw.metadata.get('content_evidence', {}).get('body_fingerprint')
        if not known and fingerprint and fingerprint != lookup_fingerprint:
            known, extra_checked = self.bus.publication_match(binding, raw, fingerprint=fingerprint)
            checked.update(extra_checked)
        known_head = None
        if known:
            # Use one database snapshot for the expected SQL version and its
            # model. A cached lookup may predate a concurrent material upgrade.
            with self.bus._connect() as db:
                head = db.execute('SELECT raw_message_id,content_hash,raw_hash,revision,data_json FROM raw_messages WHERE raw_message_id=?',
                    (known.raw_message_id,)).fetchone()
            if head:
                from .schema import RawMessage
                known_head = tuple(head)
                known = RawMessage.model_validate_json(head[4])
        if known:
            # A later aggregator copy can be longer yet omit release terms.
            # Keep the verified edition and its provenance. A scoped correction
            # from the publisher still follows the ordinary revision path.
            if (verified_release(known.metadata.get("media_enrichment", {}))
                    and not verified_release(raw.metadata.get("media_enrichment", {}))):
                raw = known
            if source.source_id == 'ibkr_news' and not raw.title and known.title:
                raw = raw.model_copy(update={'title': known.title})
            old_evidence = known.metadata.get('content_evidence', {})
            old_complete = (old_evidence.get('kind') == 'FULL'
                            or known.metadata.get('media_enrichment', {}).get('outcome') in {'FULL','SHORT_FULL'})
            new_complete = (raw.metadata.get('content_evidence', {}).get('kind') == 'FULL'
                            or raw.metadata.get('media_enrichment', {}).get('outcome') in {'FULL','SHORT_FULL'})
            if known.source_id in RELEASE_SOURCES or source.source_id in RELEASE_SOURCES:
                old_complete = verified_release(known.metadata.get("media_enrichment", {}))
            if (old_complete and not new_complete) or (
                source.source_id == 'ibkr_news' and raw.metadata.get('ibkr_content_kind') == 'flash'
                and known.metadata.get('media_enrichment', {}).get('outcome') == 'FULL'
            ):
                from .schema import content_hash_for
                raw = raw.model_copy(update={'body': known.body, 'metadata': {**raw.metadata,
                    'content_evidence': old_evidence,
                    'media_enrichment': known.metadata.get('media_enrichment', {})}})
                raw = raw.model_copy(update={'content_hash': content_hash_for(raw)})
        raw_id = (
            known.raw_message_id if known else "raw_live_" + sha256_text(key + ":" + ticker)[:32]
        )
        standard = self.bus.get_standard_for_raw(raw_id) if known else None
        standard_id = (
            standard.standard_message_id
            if standard
            else "std_live_" + sha256_text(key + ":" + ticker)[:32]
        )
        old_version = known.metadata.get("message_version", {}) if known else {}
        from .deduplication import text

        same = bool(
            known and text(known.body) == text(raw.body) and text(known.title) == text(raw.title)
        )
        revision = int(old_version.get("content_revision", 1)) + (0 if same else 1) if known else 1
        logical_id = old_version.get("logical_message_id") or "live:" + key
        metadata = {
            **(known.metadata if known else {}),
            **raw.metadata,
            "live_article_key": key,
            "article_body_result_key": key,
            "message_version": {
                **old_version,
                "logical_message_id": logical_id,
                "publication_policy": "ARTICLE_ONCE",
                "business_version": old_version.get("business_version", 1),
                "content_revision": revision,
                "classification": "BUSINESS_UPDATE" if known else "NEW_ARTICLE",
            },
            "body_update_state": {"last_checked_at": utc_now().isoformat(), "updated": bool(known)},
            "pipeline_trace": {
                **original.metadata.get("pipeline_trace", {}),
                "decision_ready_at": utc_now().isoformat(),
                **{name:row[key] for name,key in (("relevance_started_at","_relevance_started_at"),("regex_ready_at","_regex_ready_at"),("model_started_at","_model_started_at"),("model_ready_at","_model_ready_at")) if row.get(key)},
            },
        }
        if source.acquisition_mode.shared_distribution:
            metadata["distribution"] = {
                "decision_id": f"live:{key}:{ticker}:{row['revision']}:{row['terms_revision']}",
                "terms_revision": row["terms_revision"],
                "regex_hit": bool(row.get("regex_result")),
                "jev_result": row.get("jev_result"),
            }
        with self.bus._connect() as db:
            origin = state_in(db, ticker)
            consumed = (
                db.execute(
                    "SELECT i.published_at FROM stream_members m JOIN stream_items i USING(stream_item_id) "
                    "WHERE m.standard_message_id=? ORDER BY i.published_at LIMIT 1",
                    (standard_id,),
                ).fetchone()
                if known
                else None
            )
        metadata.pop("fast_match_v1", None)
        metadata.pop("v2_control_origin", None)
        if known and known.metadata.get("v2_control_origin"):
            metadata["v2_control_origin"] = known.metadata["v2_control_origin"]
        elif origin:
            metadata["v2_control_origin"] = {
                "epoch": origin["epoch"],
                "mode": origin["mode"],
                "recorded_at": utc_now().isoformat(),
            }
        raw = raw.model_copy(
            update={
                **(
                    {
                        name: getattr(known, name)
                        for name in (
                            "source_id",
                            "binding_id",
                            "source_definition_version",
                            "source_item_key",
                            "identity_key",
                            "external_id",
                            "raw_payload",
                            "raw_hash",
                            "collected_at",
                            "published_at",
                            "bootstrap_suppressed",
                            "streaming_config",
                        )
                    }
                    if known
                    else {}
                ),
                "raw_message_id": raw_id,
                "metadata": metadata,
                "processing_status": RawProcessingStatus.COMPLETED,
                "first_seen_at": known.first_seen_at if known else raw.first_seen_at,
                "revision": known.revision if known else 1,
            }
        )
        standard = bus._standardize(raw).model_copy(update={"standard_message_id": standard_id})
        item_id = "stream_live_" + sha256_text(key + ":" + ticker)[:32]
        item = StreamItem(
            stream_item_id=item_id,
            ticker=ticker,
            stream_offset=1,
            publication_mode=binding.streaming.publication_mode,
            member_count=1,
        )
        member = StreamMember(
            stream_item_id=item_id, member_index=0, standard_message_id=standard_id
        )
        from doxagent.v2_read.source_lifecycle import native_hashes

        advanced = None
        if source.advanced_dedup_enabled and raw.streaming_config.publication_mode.value == 'immediate':
            engine = self._dedup_engine(ticker)
            engine.warm(self.bus, ticker)
            feature = engine.features(raw, source)
            hit, epoch = engine.check(feature)
            advanced = (feature, epoch)
            if hit and not consumed:
                return dict(row=row, advanced=advanced, advanced_hit=hit)
        if not same and "_fast_context" in row:
            from .massive_relevance import fast_proof
            proof = fast_proof(row, source, raw, message, revision)
            if proof:
                standard = standard.model_copy(update={
                    "metadata": {**standard.metadata, "fast_match_v1": proof}
                })
        raw_json = self.bus._json(raw)
        standard_json = self.bus._json(standard)
        refs = set(native_hashes(raw_json)) | set(native_hashes(standard_json))
        from .massive_relevance import uses_massive_rules
        return dict(
            row=row,
            advanced=advanced,
            massive_regex=uses_massive_rules(source),
            raw=raw,
            standard=standard,
            raw_json=raw_json,
            standard_json=standard_json,
            refs=refs,
            item=item,
            item_json=self.bus._json(item),
            member_json=self.bus._json(member),
            known=bool(known),
            known_head=known_head,
            unchanged=same and not (
                verified_release(raw.metadata.get("media_enrichment", {}))
                and not verified_release(known.metadata.get("media_enrichment", {}))
            ),
            known_consumable_at=consumed[0] if consumed else None,
            logical_id=logical_id,
            revision=revision,
            origin_epoch=origin["epoch"] if origin else None,
            binding_version=binding.version,
            aliases=sorted(set(incoming_aliases) | set(aliases(raw))),
            checked_publications=checked,
            fingerprint=raw.metadata.get('content_evidence', {}).get('body_fingerprint'),
        )

    def publish(self, prepared):
        with self._dedup_engine(prepared['row']['ticker']).commit_lock:
            return self._publish_checked(prepared)

    def _publish_checked(self, prepared):
        dedup = self._dedup_engine(prepared['row']['ticker'])
        if pending := prepared["row"].get("_nwd_observation"):
            history, item, seconds, stamp, clock = pending
            if history.stamp(item) != stamp or clock.admission(utc_now(), seconds):
                return False
        advanced = prepared.get('advanced')
        if advanced and dedup.epochs[prepared['row']['ticker']] != advanced[1]:
            return False
        if prepared.get('advanced_hit'):
            gate, representative = prepared['advanced_hit']
            self.decision(prepared['row'], 'TEST_DUPLICATE' if prepared.get('test') else 'DEDUPLICATED',
                          error=f'ADV_DUPLICATE:{gate}:{representative}', regex=True if prepared["row"].get("_positive_regex") else prepared["row"].get("regex_result"))
            return
        receipt = self._publish(prepared)
        if receipt and isinstance(receipt, tuple) and advanced:
            dedup.remember(advanced[0], receipt[0], receipt[1])
        return receipt

    def _dedup_engine(self, ticker):
        if ticker == 'NWD':
            from doxagent.nwd.bus import engine
            return engine(self.bus, ticker)
        return self.bus.advanced_dedup

    def _publish(self, prepared):
        if prepared.get("test"):
            from .test_delivery import commit
            return commit(self, prepared)
        from doxagent.v2_control.mirror import state_in

        from .schema import PublicationMode

        row = prepared["row"]
        key = row["article_key"]
        ticker = row["ticker"]
        with self.bus.transaction() as db:
            DispatchStore.promote(db, key, ticker)
            current = db.execute(
                "SELECT published_digest,raw_id,binding_id FROM live_deliveries WHERE article_key=? AND ticker=?",
                (key, ticker),
            ).fetchone()
            if not current:
                return
            if current[2] != row["binding_id"]:
                raise RuntimeError("live_publication_configuration_changed")
            article = db.execute(
                "SELECT revision,result_ref FROM live_articles WHERE article_key=?", (key,)
            ).fetchone()
            if not article or article[0] != row["revision"] or article[1] != row["result_ref"]:
                return
            terms = db.execute(
                "SELECT current_revision FROM ticker_monitoring_terms WHERE ticker=?", (ticker,)
            ).fetchone()
            if "_fast_context" in row:
                evaluated, _ = row["_fast_context"]
                if (terms[0] if terms else None) != (evaluated[0] if evaluated else None):
                    raise RuntimeError("live_publication_terms_changed")
            elif (not prepared.get("known") or prepared.get("massive_regex")) and terms and terms[0] != row["terms_revision"]:
                raise RuntimeError("live_publication_terms_changed")
            if prepared.get("rejected"):
                if message := prepared.get("rejected_input"):
                    self.bus.record_admission(message, prepared["rejected"], "RAW_INTAKE", row["binding_id"], connection=db)
                db.execute(
                    "UPDATE live_deliveries SET state='ADMISSION_REJECTED',last_error=? "
                    "WHERE article_key=? AND ticker=?",
                    (prepared["rejected"], key, ticker),
                )
                return
            raw, standard, item = prepared["raw"], prepared["standard"], prepared["item"]
            if not prepared['known']:
                competitors = self.bus.published_candidates(db, ticker, prepared['aliases'], prepared['fingerprint'])
                if set(competitors) - prepared['checked_publications']:
                    return False  # Reprepare once outside BEGIN; keep the downloaded result.
            if current[0] == row["body_digest"] and current[1]:
                db.execute(
                    "UPDATE live_deliveries SET state='PUBLISHED',regex_result=coalesce(?,regex_result) WHERE article_key=? AND ticker=?",
                    (1 if row.get("_positive_regex") else None, key, ticker),
                )
                return
            # A tiny current-binding/ownership check, not a fresh roster snapshot.
            active = db.execute(
                "SELECT version,enabled,tombstoned_at FROM ticker_source_bindings WHERE binding_id=?",
                (row["binding_id"],),
            ).fetchone()
            control = state_in(db, ticker)
            if not active or not active[1] or active[2]:
                db.execute(
                    "UPDATE live_deliveries SET state='CANCELLED' WHERE article_key=? AND ticker=?",
                    (key, ticker),
                )
                return
            if ticker == 'NWD' and active[0] != prepared['binding_version']:
                raise RuntimeError('live_publication_configuration_changed')
            if ('_extra_relevance_checked' in row and
                    active[0] != prepared['binding_version']):
                latest = db.execute(
                    "SELECT data_json FROM ticker_source_bindings WHERE binding_id=?",
                    (row['binding_id'],),
                ).fetchone()
                from .schema import TickerSourceBinding
                if TickerSourceBinding.model_validate_json(latest[0]).extra_relevance != row['_extra_relevance_checked']:
                    raise RuntimeError('live_publication_extra_relevance_changed')
            if (control["epoch"] if control else None) != prepared["origin_epoch"]:
                raise RuntimeError("live_publication_configuration_changed")
            head = prepared.get('known_head')
            if head:
                # Runtime evidence/status writes can change data_json without
                # changing the historical SQL hash/revision columns. Compare
                # the already encoded row too; no JSON decoding in this lock.
                current_head = db.execute('SELECT raw_message_id,content_hash,raw_hash,revision,data_json FROM raw_messages WHERE raw_message_id=?',(head[0],)).fetchone()
                if current_head is None or tuple(current_head) != tuple(head):
                    return False
            if prepared.get("unchanged"):
                db.execute('UPDATE logical_message_versions SET body_fingerprint=? '
                           'WHERE raw_message_id=? AND body_fingerprint IS NOT ?',
                           (prepared['fingerprint'], raw.raw_message_id, prepared['fingerprint']))
                db.executemany('INSERT OR IGNORE INTO message_identity_aliases VALUES(?,?,?)',
                               [(ticker, a, prepared['logical_id']) for a in prepared['aliases']])
                db.execute(
                    "UPDATE live_deliveries SET state='PUBLISHED',raw_id=?,standard_id=?,decision_digest=?,"
                    "published_digest=?,consumable_at=coalesce(consumable_at,?),last_error=NULL,"
                    "first_publish_kind=CASE WHEN consumable_at IS NULL THEN (SELECT CASE "
                    "WHEN work_kind='content_update' THEN 'content_update' "
                    "WHEN work_kind IN ('capability_resume','recheck') THEN 'capability_resume' ELSE 'realtime' END "
                    "FROM live_articles WHERE article_key=live_deliveries.article_key) ELSE first_publish_kind END,"
                    "processing_started_at=coalesce(processing_started_at,(SELECT processing_started_at FROM live_articles WHERE article_key=live_deliveries.article_key)),"
                    "processing_input_revision=coalesce(processing_input_revision,(SELECT processing_input_revision FROM live_articles WHERE article_key=live_deliveries.article_key)),"
                    "initial_decision=coalesce(initial_decision,'PUBLISHED'),initial_decision_at=coalesce(initial_decision_at,?), "
                    "regex_result=coalesce(?,regex_result) "
                    "WHERE article_key=? AND ticker=?",
                    (
                        raw.raw_message_id,
                        standard.standard_message_id,
                        row["body_digest"],
                        row["body_digest"],
                        prepared.get("known_consumable_at"),
                        utc_now().isoformat(),
                        1 if row.get("_positive_regex") else None,
                        key,
                        ticker,
                    ),
                )
                return
            self._refs(db, "live_publication", raw.raw_message_id, prepared["refs"])
            db.execute(
                "INSERT INTO raw_messages(raw_message_id,ticker,source_id,binding_id,identity_key,content_hash,"
                "raw_hash,revision,processing_status,published_at,collected_at,data_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(raw_message_id) DO UPDATE SET data_json=excluded.data_json,content_hash=excluded.content_hash,"
                "processing_status=excluded.processing_status",
                (
                    raw.raw_message_id,
                    ticker,
                    raw.source_id,
                    raw.binding_id,
                    raw.identity_key,
                    raw.content_hash,
                    raw.raw_hash,
                    raw.revision,
                    raw.processing_status.value,
                    raw.published_at.isoformat(),
                    raw.collected_at.isoformat(),
                    prepared["raw_json"],
                ),
            )
            db.execute(
                "INSERT INTO standard_messages VALUES(?,?,?,?,?,?,?) ON CONFLICT(raw_message_id) "
                "DO UPDATE SET data_json=excluded.data_json",
                (
                    standard.standard_message_id,
                    raw.raw_message_id,
                    ticker,
                    raw.source_id,
                    raw.binding_id,
                    raw.published_at.isoformat(),
                    prepared["standard_json"],
                ),
            )
            db.execute(
                "INSERT OR IGNORE INTO message_content_revisions VALUES(?,?,?,?)",
                (ticker, prepared["logical_id"], prepared["revision"], prepared["raw_json"]),
            )
            if not prepared["known"]:
                db.execute(
                    "INSERT OR IGNORE INTO logical_message_versions VALUES(?,?,?,?,?,?)",
                    (
                        ticker,
                        prepared["logical_id"],
                        1,
                        raw.raw_message_id,
                        prepared['fingerprint'],
                        canonical_json(raw.metadata["message_version"]),
                    ),
                )
            else:
                db.execute('UPDATE logical_message_versions SET body_fingerprint=? '
                           'WHERE raw_message_id=? AND body_fingerprint IS NOT ?',
                           (prepared['fingerprint'], raw.raw_message_id, prepared['fingerprint']))
            for alias in prepared["aliases"]:
                db.execute(
                    "INSERT OR IGNORE INTO message_identity_aliases VALUES(?,?,?)",
                    (ticker, alias, prepared["logical_id"]),
                )
            published = db.execute(
                "SELECT 1 FROM stream_members WHERE standard_message_id=? LIMIT 1",
                (standard.standard_message_id,),
            ).fetchone()
            stamp = utc_now().isoformat()
            if not published and not raw.bootstrap_suppressed:
                if raw.streaming_config.publication_mode is PublicationMode.BUFFERED:
                    db.execute(
                        "INSERT INTO buffer_entries VALUES(?,?,?,?,?,?) ON CONFLICT(standard_message_id) "
                        "DO UPDATE SET data_json=excluded.data_json",
                        (
                            standard.standard_message_id,
                            raw.binding_id,
                            ticker,
                            raw.source_id,
                            stamp,
                            prepared["standard_json"],
                        ),
                    )
                else:
                    offset = db.execute(
                        "SELECT coalesce(max(stream_offset),0)+1 FROM stream_items WHERE ticker=?",
                        (ticker,),
                    ).fetchone()[0]
                    db.execute(
                        "INSERT INTO stream_items VALUES(?,?,?,?,?,json_set(?,'$.stream_offset',?,'$.published_at',?))",
                        (
                            item.stream_item_id,
                            ticker,
                            offset,
                            item.publication_mode.value,
                            stamp,
                            prepared["item_json"],
                            offset,
                            stamp,
                        ),
                    )
                    db.execute(
                        "INSERT INTO stream_members VALUES(?,0,?,?)",
                        (
                            item.stream_item_id,
                            standard.standard_message_id,
                            prepared["member_json"],
                        ),
                    )
                    published = True
            db.execute(
                "UPDATE live_deliveries SET state=?,raw_id=?,standard_id=?,decision_digest=?,"
                "published_digest=?,consumable_at=coalesce(consumable_at,?),last_error=NULL,"
                    "first_publish_kind=CASE WHEN consumable_at IS NULL THEN (SELECT CASE "
                    "WHEN work_kind='content_update' THEN 'content_update' "
                    "WHEN work_kind IN ('capability_resume','recheck') THEN 'capability_resume' ELSE 'realtime' END "
                    "FROM live_articles WHERE article_key=live_deliveries.article_key) ELSE first_publish_kind END,"
                "processing_started_at=coalesce(processing_started_at,(SELECT processing_started_at FROM live_articles WHERE article_key=live_deliveries.article_key)),"
                "processing_input_revision=coalesce(processing_input_revision,(SELECT processing_input_revision FROM live_articles WHERE article_key=live_deliveries.article_key)),"
                "initial_decision=coalesce(initial_decision,?),initial_decision_at=coalesce(initial_decision_at,?), "
                "regex_result=coalesce(?,regex_result) "
                "WHERE article_key=? AND ticker=?",
                (
                    "PUBLISHED"
                    if published
                    else "SUPPRESSED"
                    if raw.bootstrap_suppressed
                    else "BUFFERED",
                    raw.raw_message_id,
                    standard.standard_message_id,
                    row["body_digest"],
                    row["body_digest"],
                    (prepared.get("known_consumable_at") or stamp) if published else None,
                    'PUBLISHED' if published else 'SUPPRESSED' if raw.bootstrap_suppressed else 'BUFFERED',stamp,
                    1 if row.get('_positive_regex') else None,
                    key,
                    ticker,
                ),
            )
        if published:
            return standard.standard_message_id, datetime.fromisoformat(prepared.get('known_consumable_at') or stamp).timestamp()
