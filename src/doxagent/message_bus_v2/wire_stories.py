"""Event-driven Dow Jones materials, before per-ticker relevance.

Preparation runs outside the writer. A bounded membership snapshot is compared
under the existing intake transaction, including phantom inserts. Capture ACK
and publication therefore cannot outlive a lost assembly update.
"""
from __future__ import annotations

import json
import re
from html import unescape
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlsplit, unquote

from .ibkr_identity import DJ_CHANNELS, native_content, normalize_message
from .schema import RawMessageInput, canonical_json, sha256_text

SOURCES = {'ibkr_news', 'ibkr_broadtape_press'}
WINDOW = 120
GENERIC_URL = 'https://www.interactivebrokers.com/en/trading/providers.php'


def publisher_url(message, title):
    """Only an original-release locator, never the first incidental body link.

    Discovery does not certify completeness: existing Enrichment must verify
    the fetched title/body and LiveDelivery still requires FULL/SHORT_FULL.
    """
    html=message['raw_payload'].get('articleText', '')
    urls=[]
    for match in re.finditer(r'<a\b[^>]*href=[\"\'](https?://[^\"\']+)[\"\'][^>]*>.*?</a>',html,re.I|re.S):
        label=unescape(re.sub(r'<[^>]+>',' ',html[max(0,match.start()-100):match.end()]))
        if re.search(r'\b(?:view\s+original\s+content|original\s+(?:press\s+)?release|'
                     r'original\s+(?:news\s+)?article|read\s+(?:the\s+)?full\s+(?:press\s+)?release)\b',label,re.I):
            urls.append(match[1])
    evidence = message['metadata'].get('identity_evidence', {})
    urls += list(evidence.get('verified_urls', []))
    required = set(re.findall(r'[a-z0-9]+', title.casefold()))
    if len(required) < 6:
        return None
    found = set()
    for value in urls:
        value = unescape(value)
        try:p = urlsplit(value)
        except ValueError:continue
        host = (p.hostname or '').removeprefix('www.')
        valid = ((host == 'globenewswire.com' and '/news-release/' in p.path) or
                 (host == 'prnewswire.com' and '/news-releases/' in p.path) or
                 (host == 'businesswire.com' and '/news/home/' in p.path))
        slug_text=unquote(p.path.rsplit('/',1)[-1]).casefold()
        slug = set(re.findall(r'[a-z0-9]+',slug_text))
        numbers=set(re.findall(r'\d+',title))
        if host=='globenewswire.com':
            date=re.search(r'/news-release/(\d{4}/\d{2}/\d{2})/',p.path)
            if not date:continue
            try:
                age=abs((datetime.strptime(date[1],'%Y/%m/%d').date()-
                    datetime.fromisoformat(message['published_at'].replace('Z','+00:00')).date()).days)
            except ValueError:continue
            if age>1:
                continue
        if (valid and not p.username and len(required & slug) / len(required) >= .85
            and numbers <= set(re.findall(r'\d+',slug_text))):
            found.add(value)
    return next(iter(found)) if len(found) == 1 else None


def heading(value):
    return re.sub(r'^Press Release:\s*', '', value or '', flags=re.I).strip()


def supported(message):
    p = message.raw_payload
    return (message.metadata.get('provider') == 'ibkr' and p.get('providerCode') in DJ_CHANNELS
            and p.get('articleType') == 0 and isinstance(p.get('articleText'), str)
            and bool(re.fullmatch(re.escape(p['providerCode']) + r'\$[0-9a-fA-F]+', p.get('articleId') or '')))


def fragment(message):
    message = normalize_message(message)
    content = native_content(message.raw_payload)
    title = heading(content.title or message.title)
    match = re.search(r'\s+-([0-9]+)-\s*$', title)
    prefix = title[:match.start()].strip() if match else title
    words = re.findall(r'\w+', prefix.casefold())
    f = message.metadata.get('wire_fragment', {})
    scope = message.metadata.get('body_access_scope', 'public')
    mode = message.metadata.get('_delivery_mode', 'production')
    bucket = sha256_text(canonical_json([scope, mode, content.language or '', words[:3]]))
    alias = [message.raw_payload['articleId'].split('$')[-1].lower(), message.published_at.date().isoformat()]
    body = content.body or ''
    return message, dict(bucket=bucket, stamp=message.published_at.timestamp(), title=title,
        prefix=prefix, part=int(match[1]) if match else 1, is_part=bool(match),
        marker=f.get('terminal', 'UNKNOWN'), kind=content.kind, body=body,
        digest=sha256_text(canonical_json([title, body])), alias=canonical_json(alias),
        scope_key=canonical_json([scope, mode, content.language or '']))


def assembled_content(payload):
    """Recheck native constituent evidence instead of trusting a FULL flag."""
    parts = payload.get('wire_parts')
    if not isinstance(parts, list) or not 2 <= len(parts) <= 32:
        return None
    bodies = []
    root_title = None
    language = None
    for n, p in enumerate(parts, 1):
        if not isinstance(p, dict) or p.get('providerCode') not in DJ_CHANNELS or p.get('articleType') != 0:
            return None
        c = native_content(p)
        if n == 1:
            language = c.language
        elif c.language != language:
            return None
        title = heading(c.title)
        mark = re.search(r'\s+-([0-9]+)-\s*$', title)
        if n == 1:
            if mark:
                return None
            root_title = title
        elif not mark or int(mark[1]) != n or not root_title.startswith(title[:mark.start()].strip()):
            return None
        if not c.body or c.kind != 'article' or (c.complete != (n == len(parts))):
            return None
        if n < len(parts) and c.terminal != 'MORE':
            return None
        bodies.append(c.body)
    return '\n\n'.join(bodies)


class WireBatch(list):
    def __init__(self, rows, snapshots, updates, aliases=(), observations=()):
        self.observations = observations
        super().__init__(rows)
        self.snapshots, self.updates = snapshots, updates
        self.aliases = aliases

    def commit(self, db):
        for keys, expected in self.aliases:
            current = [(r[0], r[1]) for r in db.execute(
                'SELECT id,revision FROM wire_story_inputs WHERE alias IN '
                '(SELECT value FROM json_each(?)) ORDER BY id', (canonical_json(keys),))]
            if current != expected:
                raise RuntimeError('wire_story_snapshot_changed')
        for bucket, low, high, expected in self.snapshots:
            current = [(r[0], r[1]) for r in db.execute(
                'SELECT id,revision FROM wire_story_inputs WHERE bucket=? AND stamp BETWEEN ? AND ? ORDER BY id',
                (bucket, low, high))]
            if current != expected:
                raise RuntimeError('wire_story_snapshot_changed')
        for row in self.updates:
            db.execute('INSERT INTO wire_story_inputs(id,bucket,stamp,alias,revision,payload) VALUES(?,?,?,?,1,?) '
                       'ON CONFLICT(id) DO UPDATE SET payload=excluded.payload,revision=revision+1', row)


@dataclass
class WireStories:
    live: object

    @staticmethod
    def migrate(db):
        db.execute('CREATE TABLE IF NOT EXISTS wire_story_inputs('
                   'id TEXT PRIMARY KEY,bucket TEXT NOT NULL,stamp REAL NOT NULL,alias TEXT NOT NULL,'
                   'revision INTEGER NOT NULL,payload TEXT NOT NULL)')
        db.execute('CREATE INDEX IF NOT EXISTS wire_story_window ON wire_story_inputs(bucket,stamp,id)')
        db.execute('CREATE INDEX IF NOT EXISTS wire_story_alias ON wire_story_inputs(alias,id)')
        from doxagent.v2_read.artifact_registry import native_triggers
        native_triggers(db, 'wire_story_inputs', ['payload'], 'NEW.id')

    def prepare(self, source, targets, messages, *, observed_at, unit, bootstrap=False, admission=None, recheck=False):
        repo = self.live.bus
        normal, incoming, observations = [], [], []
        for msg in messages:
            msg = msg if isinstance(msg, RawMessageInput) else RawMessageInput.model_validate(msg)
            if not supported(msg):
                normal.append(msg)
                continue
            msg = msg.model_copy(update={'metadata': {**msg.metadata,
                '_delivery_mode': source.delivery_mode}})
            msg, f = fragment(msg)
            if f['kind'] == 'empty':
                continue
            identity = sha256_text(canonical_json([source.source_id, msg.raw_payload['providerCode'],
                f['alias'], f['bucket'], f['digest']]))
            incoming.append(dict(id=identity, fragment=f, message=msg.model_dump(mode='json'),
                source_id=source.source_id, targets=[list(t) for t in targets], observed_at=observed_at,
                unit=unit, bootstrap=bootstrap,
                admission=admission.model_dump(mode='json') if admission else None))
        rows = self.live._prepare_input(source, targets, normal, observed_at=observed_at, unit=unit,
            bootstrap=bootstrap, admission=admission, recheck=recheck) if normal else []
        if not incoming:
            return rows
        # Merge intersecting ranges so concurrent members cannot evade the CAS.
        ranges = {}
        for item in incoming:
            f = item['fragment']; bucket = f['bucket']
            low, high = f['stamp'] - WINDOW, f['stamp'] + WINDOW
            previous = ranges.get(bucket)
            ranges[bucket] = (min(low, previous[0]), max(high, previous[1])) if previous else (low, high)
        snapshots, updates, aliases = [], [], []
        for bucket, (low, high) in ranges.items():
            with repo._connect() as db:
                stored = db.execute('SELECT id,revision,payload FROM wire_story_inputs '
                    'WHERE bucket=? AND stamp BETWEEN ? AND ? ORDER BY id', (bucket, low, high)).fetchall()
            snapshots.append((bucket, low, high, [(r[0], r[1]) for r in stored]))
            known = {r[0]: json.loads(r[2]) if isinstance(r[2], str) else r[2] for r in stored}
            keys = sorted({sha256_text(canonical_json([v['fragment']['scope_key'], v['fragment']['alias']]))
                for v in [*known.values(), *(v for v in incoming if v['fragment']['bucket'] == bucket)]})
            # A correction can change every headline word. Resolve native aliases
            # independently of the title-prefix assembly index, including CAS.
            with repo._connect() as db:
                related = db.execute('SELECT id,revision,payload FROM wire_story_inputs WHERE alias IN '
                    '(SELECT value FROM json_each(?)) ORDER BY id', (canonical_json(keys),)).fetchall()
            aliases.append((keys, [(r[0],r[1]) for r in related]))
            known.update({r[0]: json.loads(r[2]) if isinstance(r[2], str) else r[2] for r in related})
            changed = False
            for item in (v for v in incoming if v['fragment']['bucket'] == bucket):
                old = known.get(item['id'])
                if old:
                    union = sorted({tuple(t) for t in old['targets'] + item['targets']})
                    sdk=item['message']['raw_payload'].get('sdk_body') or {}
                    peers=[v for v in known.values() if v['fragment']['alias']==item['fragment']['alias']
                           and v['fragment']['scope_key']==item['fragment']['scope_key']]
                    def physical_time(value):
                        p=value['message']['raw_payload'].get('sdk_body') or {}
                        return datetime.fromisoformat((p.get('result_at') or value['observed_at']).replace('Z','+00:00')).timestamp()
                    newest=max(peers,key=physical_time)
                    # A real A -> B -> A correction is different from a late
                    # cached copy of A. Unchanged fresh polls still do no write.
                    returned_revision=bool(sdk.get('result_at') and not sdk.get('cache_reused')
                        and newest['fragment']['digest']!=item['fragment']['digest']
                        and physical_time(item)>physical_time(newest))
                    if union == sorted(tuple(t) for t in old['targets']) and not returned_revision:
                        continue
                    item = dict(item if returned_revision else old, targets=[list(t) for t in union])
                # Preserve the first canonical identity even if another channel
                # or a different provider article ID carries identical content.
                f = item['fragment']
                equivalent = [v for v in known.values() if
                    v['fragment']['scope_key'] == f['scope_key'] and (v['fragment']['alias'] == f['alias'] or
                    (v['fragment']['stamp'] == f['stamp'] and v['fragment']['digest'] == f['digest']))]
                item['material_identity'] = (min(equivalent, key=lambda v: v['observed_at'])['material_identity']
                    if equivalent else 'ibkr:material:' + sha256_text(canonical_json([f['scope_key'], f['alias']])))
                known[item['id']] = item
                changed = True
                encoded = repo.content.encode(item)
                updates.append((item['id'], bucket, f['stamp'],
                    sha256_text(canonical_json([f['scope_key'],f['alias']])), encoded))
            if not changed:
                continue
            for output in self.materials(list(known.values())):
                origin, message, output_targets = output
                selected = source if origin['source_id'] == source.source_id else repo.get_source(origin['source_id'])
                if selected is None or selected.delivery_mode != message.metadata.get('_delivery_mode','production'):
                    continue
                from .admission import AdmissionContext
                context = AdmissionContext.model_validate(origin['admission']) if origin['admission'] else admission
                prepared = self.live._prepare_input(selected, [tuple(t) for t in output_targets], [message],
                    observed_at=max(v['observed_at'] for v in known.values()), unit=origin['unit'],
                    bootstrap=origin['bootstrap'], admission=context, recheck=recheck,
                    wire_observations=observations)
                if not message.metadata['wire_material']['complete']:
                    # A per-story fallback, not a wait window for normal news.
                    due = (datetime.fromisoformat(origin['observed_at']) + timedelta(seconds=2)).isoformat()
                    for row in prepared:
                        row['body_due'] = due
                rows.extend(prepared)
        return WireBatch(rows, snapshots, updates, aliases, observations)

    @staticmethod
    def materials(observations):
        # Keep the latest observed revision of each native article. Arrival order
        # cannot let an old cached edition overwrite a newer physical SDK result.
        latest = {}
        conflicts = set()
        for o in observations:
            msg = o['message']; f = o['fragment']
            sdk = msg['raw_payload'].get('sdk_body') or {}
            at = datetime.fromisoformat((sdk.get('result_at') or o['observed_at']).replace('Z', '+00:00')).timestamp()
            key = (f['scope_key'], f['alias'])
            rank = (f['kind'] == 'article' and bool(f['body']), at)
            if key not in latest or rank > latest[key][0]:
                latest[key] = (rank, o)
                conflicts.discard(key)
            elif rank == latest[key][0] and f['digest'] != latest[key][1]['fragment']['digest']:
                conflicts.add(key)
        # Content versions are global, but targets and their admission owners
        # remain attached to each original source observation.
        values = []
        for o in observations:
            key=(o['fragment']['scope_key'], o['fragment']['alias'])
            if key in conflicts:
                continue
            selected = latest[key][1]
            values.append(dict(o, message=selected['message'], fragment=selected['fragment'],
                evidence_id=selected['id'],evidence_observed_at=selected['observed_at']))
        roots = {}
        for o in values:
            f = o['fragment']
            if not f['is_part']:
                roots.setdefault(o['material_identity'], []).append(o)
        results = []
        for identity, equivalents in roots.items():
            root = max(equivalents, key=lambda v: v['observed_at']); f = root['fragment']
            complete = True
            members = {1: [root]}
            if f['marker'] == 'MORE' and f['kind'] != 'flash':
                for o in values:
                    p = o['fragment']
                    if not p['is_part'] or abs(p['stamp'] - f['stamp']) > WINDOW:
                        continue
                    candidates = [k for k, rr in roots.items() if
                        any(r['fragment']['marker'] == 'MORE' and r['fragment']['kind'] != 'flash'
                            and r['fragment']['title'].startswith(p['prefix'])
                            and abs(p['stamp'] - r['fragment']['stamp']) <= WINDOW for r in rr)]
                    if candidates == [identity] and len(p['prefix']) >= 20:
                        members.setdefault(p['part'], []).append(o)
                nums = sorted(members)
                ends = [n for n, os in members.items() if any(o['fragment']['marker'] == 'END' for o in os)]
                if (len(ends) != 1 or nums != list(range(1, ends[0] + 1)) or len(nums) > 32
                    or any(len({o['fragment']['digest'] for o in os}) != 1 for os in members.values())):
                    complete = False
                if complete:
                    chosen = [min(members[n], key=lambda v: v['observed_at']) for n in nums]
                    parts = [o['message']['raw_payload'] for o in chosen]
                    body = assembled_content({'wire_parts': parts})
                    complete = body is not None and len(body) <= 1_000_000
                if not complete:
                    target = publisher_url(root['message'], f['title'])
                    if not target:
                        continue  # Durable fragments retain the unresolved evidence.
                    chosen, parts, body = [root], None, None
            else:
                chosen, parts, body = [root], None, f['body']
            msg = RawMessageInput.model_validate(root['message'])
            from .body_results import article_key
            legacy = article_key(msg, root['source_id'])
            from .body_results import access_scope
            from .deduplication import language
            core = msg.raw_payload['articleId'].split('$')[-1]
            legacy_keys = [legacy]
            # Bounded migration aliases for the old channel-scoped generic URL
            # owners. No history scan/backfill or replay of old Cases.
            for sid in sorted(SOURCES):
                for channel in DJ_CHANNELS:
                    locator = sid + ':' + channel + ':' + channel + '$' + core
                    for lang in {language(msg,sid), ''}:
                        old = sha256_text(canonical_json([locator,access_scope(msg,sid),lang]))
                        legacy_keys.append(('test_' if msg.metadata.get('_delivery_mode')=='test' else '')+old)
            material = dict(identity=identity, digest=sha256_text(canonical_json([heading(msg.title),body or ''])), complete=complete,
                legacy_keys=legacy_keys,
                status='READY' if complete else 'AWAITING_VERIFIED_FULL_BODY',
                members=[dict(article_id=o['message']['raw_payload']['articleId'],
                              input_id=o['evidence_id'], observed_at=o['evidence_observed_at'],
                              digest=o['fragment']['digest']) for o in chosen])
            raw = dict(msg.raw_payload)
            if parts:
                raw['wire_parts'] = parts
            msg = msg.model_copy(update=dict(title=heading(msg.title), body=body,
                summary=msg.summary if complete else None, url=GENERIC_URL if complete else target,
                raw_payload=raw, external_id=identity, source_item_key=identity,
                metadata={**msg.metadata, 'wire_material': material,
                    'identity_evidence': {'id_kind': 'stable_article', 'url_kind': 'generic' if complete else 'article',
                                         'verified_article_aliases': [identity, 'ibkr:dowjones:'+core.lower()]},
                    'wire_original_url': msg.url}))
            # A global observation can add targets; each source still owns its
            # original bindings/admission. Existing article/ticker uniqueness
            # resolves competing direct and shared lanes under the writer.
            origins = {}
            relevant = equivalents + [o for os in members.values() for o in os]
            for o in relevant:
                entry=origins.setdefault(o['source_id'], [o, {}])
                if o['observed_at'] > entry[0]['observed_at']:
                    entry[0]=o
                for binding,ticker,revision in o['targets']:
                    entry[1][(binding,ticker)]=max(revision,entry[1].get((binding,ticker),revision))
            for origin, ts in origins.values():
                if ts:
                    results.append((origin, msg, [[*t,rev] for t,rev in sorted(ts.items())]))
        return results
