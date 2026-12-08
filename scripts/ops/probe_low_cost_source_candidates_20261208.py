"""Finite public endpoint reconnaissance: single sends, no Chrome or ingestion."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

from lxml import html,etree
from doxagent.message_bus_v2.publisher_http import PublisherClients
from doxagent.message_bus_v2.http_routes import HTTP_EGRESSES


async def main():
    p=argparse.ArgumentParser();p.add_argument('input',type=Path);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    candidates=json.loads(a.input.read_text());assert 0<len(candidates)<=80
    a.output.mkdir(parents=True,exist_ok=True);http=PublisherClients();slots=asyncio.Semaphore(3)
    async def one(item):
        async with slots:
            t=time.monotonic();row={'at':datetime.now(timezone.utc).isoformat(),**item}
            try:
                route=item.get('route','direct');method=item.get('method','GET')
                r=await http.request((item['url'].split('/')[2],route),method,item['url'],
                    proxy=HTTP_EGRESSES[route],timeout=8,allow_redirects=False,
                    headers={'Accept':'application/rss+xml,application/xml,text/html,application/json;q=0.9,*/*;q=0.8'})
                raw=r.content;row.update(status=r.status_code,bytes=len(raw),content_type=r.headers.get('content-type'),
                    location=r.headers.get('location'),retry_after=r.headers.get('retry-after'),age=r.headers.get('age'))
                if r.status_code==200:
                    key=hashlib.sha256((method+item['url']+route).encode()).hexdigest()[:20]
                    path=a.output/(key+'.body');path.write_bytes(raw);row['file']=str(path)
                    if 'pdf'not in (r.headers.get('content-type')or''):
                        try:
                            d=html.fromstring(raw);row.update(title=d.xpath('string(//title)')[:160],
                                links=d.xpath('//link[@rel="alternate"]/@href'),
                                scripts=d.xpath('//script[@src]/@src')[:12])
                        except Exception:pass
                        try:
                            d=etree.fromstring(raw);row.update(xml_root=d.tag,items=len(d.xpath('//*[local-name()="item" or local-name()="entry"]')))
                        except Exception:pass
            except Exception as e:row.update(error=type(e).__name__,detail=str(e)[:160])
            row['ms']=round((time.monotonic()-t)*1000);print(json.dumps(row),flush=True)
            return row
    try:rows=await asyncio.gather(*(one(item)for item in candidates))
    finally:await http.close()
    (a.output/'receipts.json').write_text(json.dumps(rows,indent=2))


if __name__=='__main__':asyncio.run(main())
