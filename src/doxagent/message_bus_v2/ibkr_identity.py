"""IBKR delivery IDs remain intact; known Dow Jones channels share a story."""

from __future__ import annotations

import re
from html import unescape
from typing import NamedTuple

DJ_CHANNELS = ('DJ-GM', 'DJ-N', 'DJ-RT', 'DJ-RTA', 'DJ-RTE', 'DJ-RTG', 'DJ-RTPRO')


def story_id(message, source_id='ibkr_news'):
    if source_id not in {'ibkr_news', 'ibkr_broadtape_press'} or message.metadata.get('provider') != 'ibkr':
        return None
    material = message.metadata.get('wire_material')
    if material:
        return material['identity']
    payload = message.raw_payload
    code = payload.get('providerCode') or message.metadata.get('provider_code')
    article = payload.get('articleId') or message.metadata.get('article_id') or ''
    if code in DJ_CHANNELS and isinstance(article, str) and (match := re.fullmatch(re.escape(code) + r'\$([0-9a-fA-F]+)', article)):
        return 'ibkr:dowjones:' + match[1].lower()
    return None


class NativeContent(NamedTuple):
    title: str | None
    body: str | None
    kind: str
    language: str | None
    complete: bool
    terminal: str


def native_content(payload):
    headline = str(payload.get('headline') or '')
    header = re.match(r'^(?:\{[^}]+\}\s*)+', headline)
    language = re.search(r'(?:^|[{:])L:([^:}]+)', (header[0] if header else '') or str(payload.get('extraData') or ''))
    title = re.sub(r'^(?:\{[^}]+\}\s*)+', '', headline).strip()
    code = payload.get('providerCode')
    if code in DJ_CHANNELS:
        title = re.sub(r'^[!*]+\s*', '', title).strip()
    title = title if re.search(r'[^\W_]', title) else None
    raw = payload.get('articleText')
    # Strip actual markup, preserving clinical/financial comparisons such as
    # "p <0.05 and response >50%" that are plain business text.
    tags = r'<(?:/?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]*?)?/?|!--[\s\S]*?--)>'
    body = re.sub(r'\s+', ' ', unescape(re.sub(tags, ' ', raw))).strip() if isinstance(raw, str) else ''
    kind = 'article'
    footer = None
    if code in DJ_CHANNELS:
        footers = list(re.finditer(r'\((END|MORE TO FOLLOW)\)\s+Dow Jones Newswires\b', body, re.I))
        footer = footers[-1] if footers else None
        if footer:
            body = body[:footer.start()].strip()
            if not body:
                kind = 'flash' if title and footer[1].upper() == 'MORE TO FOLLOW' else 'empty'
                body = title if kind == 'flash' else ''
    languages = sorted(set(v.strip().lower() for v in language[1].split(','))) if language else []
    return NativeContent(title, body or None, kind, ','.join(languages) or None,
                         bool(footer and footer[1].upper() == 'END'),
                         'END' if footer and footer[1].upper() == 'END' else 'MORE' if footer else 'UNKNOWN')


def normalize_message(message):
    """Also normalize old durable SDK inputs, outside the database writer."""
    if message.metadata.get('provider') != 'ibkr' or message.metadata.get('wire_material'):
        return message
    payload = message.raw_payload
    # A missing/timed-out article response is not a verified headline-only flash.
    if payload.get('articleType') != 0 or not isinstance(payload.get('articleText'), str):
        return message
    content = native_content(payload)
    part = re.search(r'\s+-([0-9]+)-\s*$', content.title or '')
    fragment = {'part': int(part[1]) if part else 1, 'terminal': content.terminal,
                'kind': content.kind, 'complete': bool(content.complete and not part)}
    evidence = dict(message.metadata.get('identity_evidence', {}))
    if identity := story_id(message):
        evidence['verified_article_aliases'] = list(dict.fromkeys(
            [*evidence.get('verified_article_aliases', []), identity]))
    return message.model_copy(update={
        'title': content.title if 'headline' in payload else message.title, 'body': content.body,
        'metadata': {**message.metadata, 'identity_evidence': evidence,
                     'ibkr_content_kind': content.kind,
                     'wire_fragment': fragment,
                     **({'language': content.language} if content.language else {})}})
