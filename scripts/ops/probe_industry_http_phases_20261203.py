"""Finite, read-only same-method/route curl comparison. No production captures."""
import asyncio
import json
import time
from dataclasses import dataclass

from curl_cffi import CurlInfo, CurlOpt
from doxagent.message_bus_v2.publisher_http import PublisherSession
from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES
from doxagent.message_bus_v2.public_listing import RECIPES
from doxagent.message_bus_v2.rss_http_race import RECIPES as RACE
from doxagent.message_bus_v2.fintech_sources import listing_recipes as fintech
from doxagent.message_bus_v2.biopharma_sources import listing_recipes as biopharma
from doxagent.message_bus_v2.energy_catalog import SOURCES


class MeasuredSession(PublisherSession):
    async def pop_curl(self):
        curl = await super().pop_curl()
        started = time.monotonic()
        self.phases = {'started': started}

        def debug(kind, data):
            # Record phases only. Never retain headers, cookies or payload bytes.
            if kind == 2 and data.startswith((self.method + ' ').encode()):
                self.phases.setdefault('sent_ms', round((time.monotonic()-started)*1000))
            elif kind == 1 and 'sent_ms' in self.phases and data.startswith(b'HTTP/'):
                self.phases.setdefault('headers_ms', round((time.monotonic()-started)*1000))
            elif kind == 3 and 'sent_ms' in self.phases:
                self.phases.setdefault('body_first_ms', round((time.monotonic()-started)*1000))

        curl.setopt(CurlOpt.VERBOSE, 1)
        curl.setopt(CurlOpt.DEBUGFUNCTION, debug)
        return curl

    def release_curl(self, curl):
        self.phases['finished_ms'] = round((time.monotonic()-self.phases['started'])*1000)
        self.info = {}
        for key in ('NAMELOOKUP_TIME', 'CONNECT_TIME', 'APPCONNECT_TIME',
                    'STARTTRANSFER_TIME', 'TOTAL_TIME', 'NUM_CONNECTS', 'HTTP_VERSION'):
            try:
                self.info[key] = curl.getinfo(getattr(CurlInfo, key))
            except Exception:
                pass
        super().release_curl(curl)


@dataclass
class Probe:
    source: str
    url: str
    method: str = 'GET'
    route: str = 'direct'


async def main():
    probes = [Probe(s, r.url, r.method, r.route)
              for s in ['canary_media'] for r in RECIPES[s]]
    probes += [Probe('ans_nuclear_newswire', r.url, r.method, r.route)
               for r in RACE['ans_nuclear_newswire']]
    probes += [Probe('cointelegraph_crypto', r.url, r.method, r.route)
               for r in fintech()['cointelegraph_crypto']]
    probes += [Probe('nist_news', u, 'POST', SOURCES['nist_news'].route)
               for u in SOURCES['nist_news'].urls]
    probes += [Probe('taiho_press_releases', r.url, r.method, r.route)
               for r in biopharma()['taiho_press_releases']]
    probes += [Probe('shephard_uncrewed', u) for u in (
        'https://www.shephardmedia.com/news/uv-online/feed/',
        'https://www.shephardmedia.com/news/uv-online/')]
    sem = asyncio.Semaphore(2)

    async def one(p):
        async with sem:
            out=[]
            async with MeasuredSession(impersonate='chrome', trust_env=False, max_clients=1) as warm:
                for label in ['first', 'reused_after_20s', 'fresh_control']:
                    if label == 'reused_after_20s':
                        await asyncio.sleep(20)
                    fresh = MeasuredSession(impersonate='chrome', trust_env=False, max_clients=1) if label=='fresh_control' else None
                    session=fresh or warm
                    session.method=p.method
                    began=time.monotonic()
                    result={'source':p.source,'url':p.url,'method':p.method,'route':p.route,'sample':label}
                    try:
                        x=await session.request(p.method,p.url,proxy=HTTP_EGRESSES[p.route],
                            headers={'Cache-Control':'no-cache'},allow_redirects=False,timeout=8)
                        result.update(status=x.status_code,bytes=len(x.content))
                    except Exception as e:
                        result.update(error=type(e).__name__,code=getattr(e,'code',None))
                    finally:
                        result.update(elapsed_ms=round((time.monotonic()-began)*1000),
                            phases={k:v for k,v in getattr(session,'phases',{}).items() if k!='started'},
                            curl=getattr(session,'info',{}))
                        out.append(result)
                        if fresh:
                            await fresh.close()
            return out

    print(json.dumps(await asyncio.gather(*(one(p) for p in probes))))


if __name__=='__main__':
    asyncio.run(main())
