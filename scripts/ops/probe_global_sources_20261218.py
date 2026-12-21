"""Bounded production HTTP/parser checks; no publishing or owner construction."""
import asyncio
import json
import sqlite3
import time
import sys
from pathlib import Path
from urllib.parse import urlencode

from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.schema import IrEndpointSpec
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing

IDS = {'cohr.corporate', 'cohr.financial', 'rklb.ir', 'xene.press', 'rgnx.press',
       'prax.press', 'cgem.press', 'usar.press', 'gpcr.press', 'absi.press', 'kod.press', 'leu.press'}


def candidate(row):
    row = json.loads(json.dumps(row))
    if row['endpoint_id'] == 'leu.press':
        row.update(entry_url='https://investors.centrusenergy.com/feed/PressRelease.svc/GetPressReleaseList?' + urlencode(dict(LanguageId=1, bodyType=0, pressReleaseDateFilter=1, categoryId='00000000-0000-0000-0000-000000000000', year=-1, pageNumber=0, pageSize=40, includeTags='true')),
                   parser_ref='q4', method='json', parser_parameters={'http_route': 'sg-standard-1', 'midnight_date_only': True, 'include_revision': True})
    else:
        row['parser_parameters']['http_route'] = 'de-standard-1'
    return row


async def main():
    db = sqlite3.connect('file:/data/bus/bus.sqlite3?mode=ro', uri=True, timeout=2)
    raw = db.execute("select data_json from source_definitions where source_id='corporate_ir_press_releases'").fetchone()[0]
    db.close()
    rows = [candidate(r) for r in json.loads(raw)['default_parameters']['endpoints'] if r['endpoint_id'] in IDS]
    client = PublicHttp()
    sem = asyncio.Semaphore(3)
    verified = set()
    async def one(row):
        async with sem:
            started = time.monotonic()
            try:
                spec = IrEndpointSpec.model_validate(row)
                cap = await client.fetch(spec)
                if cap.status != 200:
                    raise ValueError('http_' + str(cap.status))
                parsed = parse_listing(spec, cap.body, cap.url)
                messages = parsed[0]
                if not messages:
                    raise ValueError('empty_candidate')
                verified.add(spec.endpoint_id)
                first = messages[0] if messages else None
                print(json.dumps({'endpoint': spec.endpoint_id, 'seconds': round(time.monotonic()-started,3), 'items': len(messages), 'first': {'title': first.title, 'url': first.url, 'published_at': str(first.published_at)} if first else None, 'candidate': row}), flush=True)
            except Exception as exc:
                print(json.dumps({'endpoint': row['endpoint_id'], 'error': type(exc).__name__ + ':' + str(exc), 'candidate': row}), flush=True)
    try:
        await asyncio.gather(*(one(r) for r in rows))
    finally:
        await client.close()
    if '--apply' in sys.argv:
        if verified != IDS:
            raise RuntimeError('All IR candidates must pass before applying: ' + str(IDS - verified))
        from doxagent.message_bus_v2.repository import MessageBusV2Repository
        from doxagent.message_bus_v2.service import MessageBusV2Service
        from doxagent.message_bus_v2.schema import UpdateActor
        repo = MessageBusV2Repository('/data/bus/bus.sqlite3', initialize=False)
        service = MessageBusV2Service(repo, enrichment_queue_enabled=True)
        with repo.atomic_intake():
            current = service.require_source('corporate_ir_press_releases')
            if current.version != json.loads(raw)['version']:
                raise RuntimeError('source changed during preflight')
            backup = Path('/data/bus/global-source-repair-20261218.before.private.json')
            if backup.exists() and backup.read_text() != raw:
                raise RuntimeError('existing backup differs from current source')
            if not backup.exists():
                backup.write_text(raw)
            backup.chmod(0o600)
            params = current.model_dump(mode='json')['default_parameters']
            params['endpoints'] = [{**candidate(row), 'revision': row['revision'] + 1} if row['endpoint_id'] in IDS else row for row in params['endpoints']]
            updated = service.update_source(current.source_id, {'default_parameters': params}, actor=UpdateActor.AGENT,
                reason='2026-12-18 verified IR CDN routes and Centrus Q4 migration; preserve polling and admission')
        print(json.dumps({'applied_ir_version': updated.version, 'endpoints': sorted(verified)}), flush=True)


if __name__ == '__main__':
    asyncio.run(main())
