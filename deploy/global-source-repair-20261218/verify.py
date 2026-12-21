"""Focused contract regression and optional bounded live parser acceptance."""
import asyncio
import json
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

from doxagent.message_bus_v2.sec_edgar.latest import parse_html, latest_url
from doxagent.message_bus_v2.public_listing import RECIPES, parse_listing
from doxagent.message_bus_v2.technology_sources import TechnologyHttp
from doxagent.message_bus_v2.schema import utc_now
from doxagent.message_bus_v2 import space_verizon


def regression():
    assert parse_html('<title>Latest EDGAR Filings</title><div>No matching filings.</div>') == []
    for raw in ['<title>Access Denied</title><div>No matching filings.</div>',
                '<title>Latest EDGAR Filings</title><p>Unexpected response</p>',
                '<title>Latest EDGAR Filings</title><script>No matching filings.</script>']:
        try:
            parse_html(raw)
        except ValueError:
            pass
        else:
            raise AssertionError('Invalid SEC response accepted')
    recipe = RECIPES['occ_newsroom'][0]
    raw = '''<table><tr><td data-column="Date">12/17/2026</td><td data-column="Title"><a href="/news-issuances/news-releases/2026/nr-occ-2026-118.html">Release</a></td><td data-column="Type">News Release</td></tr><tr><td data-column="Date">12/17/2026</td><td data-column="Title"><a href="/excluded">Excluded</a></td><td data-column="Type">Other</td></tr></table>'''
    rows = parse_listing(recipe, None, raw, utc_now())
    assert len(rows) == 1 and rows[0].title == 'Release'
    assert RECIPES['theblock_crypto'][0].method == 'GET'
    print('Contract regressions passed', flush=True)


async def verizon_regression():
    calls = []
    class Fake:
        http = SimpleNamespace()
        async def _fetch(self, url, spec, headers=None):
            calls.append(url)
            if url.endswith('/news'):
                return SimpleNamespace(status=200, text='<script src="/99999-abcdef.js"></script>')
            if url.endswith('.js'):
                return SimpleNamespace(status=200, text='["https://www.verizon.com/about/nextgen/api","public-test-value"]')
            assert headers == {'apikey': 'public-test-value'}
            return SimpleNamespace(status=200, text='{}')
    adapter = Fake()
    recipe = SimpleNamespace(feed='https://www.verizon.com/about/news')
    await space_verizon.capture(adapter, recipe, None)
    await space_verizon.capture(adapter, recipe, None)
    assert len(calls) == 4, calls  # bootstrap + one chunk + two list requests
    print('Verizon rotation/cache regression passed', flush=True)


async def live():
    from doxagent.message_bus_v2.sec_edgar.http import SecHttp
    from doxagent.message_bus_v2.technology_sources import SOURCES as TECH
    from doxagent.message_bus_v2.fintech_sources import SOURCES as FIN
    from doxagent.message_bus_v2.space_sources import SOURCES as SPACE
    from doxagent.message_bus_v2.sec_edgar.latest import parse_atom
    h = SecHttp('discovery')
    try:
        for channel, start in [('html', 0), ('html', 4200), ('atom', 0)]:
            status, headers, raw = await h.get(latest_url(channel, start), max_bytes=2097152)
            rows = (parse_html if channel == 'html' else parse_atom)(raw)
            print(json.dumps({'source':'SEC', 'channel':channel, 'start':start, 'status':status, 'items':len(rows)}), flush=True)
    finally:
        await h.close()
    http = TechnologyHttp()
    try:
        for sid in ['theblock_crypto', 'ledgerinsights_news', 'occ_newsroom', 'att_news', 'asts_commercial_newsrooms']:
            recipe = next((r for r in RECIPES[sid] if r.parser == 'space_verizon'), RECIPES[sid][0])
            spec = (FIN | SPACE | TECH)[sid]
            spec = replace(spec, route=recipe.route, transport=recipe.transport)
            started = time.monotonic()
            if recipe.parser == 'space_verizon':
                class Adapter:
                    def __init__(self): self.http = http
                    async def _fetch(self, url, spec, headers=None): return await http.fetch(url, spec, headers=headers)
                cap = await space_verizon.capture(Adapter(), recipe, spec)
            else:
                cap = await http.fetch(recipe.url, spec, method=recipe.method)
            assert cap.status == 200, (sid, cap.status)
            rows = parse_listing(recipe, spec, cap.text, utc_now())
            assert rows, sid
            print(json.dumps({'source':sid, 'items':len(rows), 'seconds':round(time.monotonic()-started,3)}), flush=True)
    finally:
        await http.close()


async def main():
    regression()
    await verizon_regression()
    if '--live' in sys.argv:
        await live()


if __name__ == '__main__':
    asyncio.run(main())
