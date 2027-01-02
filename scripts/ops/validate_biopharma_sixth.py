"""Read-only real HTTP acceptance. Never inserts historical messages into the Bus."""
import argparse
import asyncio
import json
import re
import time
from datetime import datetime, timezone
from types import SimpleNamespace

from lxml import html
from doxagent.message_bus_v2.biopharma_sixth import ir_endpoints
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as ir_parse
from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
from doxagent.message_bus_v2.biopharma_sources import SOURCES, initial_sources, listing_recipes
from doxagent.message_bus_v2.public_listing import parse_listing
from doxagent.message_bus_v2.technology_sources import TechnologyHttp
from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord


def emit(**data):
    print(json.dumps({'at':datetime.now(timezone.utc).isoformat(),**data},ensure_ascii=False),flush=True)


def native_audit(raw, content, url):
    """Compare source paragraphs and table cells, including the end of the release."""
    doc=html.fromstring(raw)
    from doxagent.content_enrichment.release_text import release_text, ir_scopes
    from doxagent.content_enrichment.publisher_documents import body_nodes, publisher_host
    scopes=doc.xpath('//*[contains(concat(" ",normalize-space(@class)," ")," field--name-body ") or contains(concat(" ",normalize-space(@class)," ")," field--name-field-nir-news-body ")]')
    if not scopes:scopes=body_nodes(doc,url)
    if not scopes:scopes=ir_scopes(doc,publisher_host(url),[])
    if not scopes:return {}
    scope=max(scopes,key=lambda n:len(n.text_content()))
    norm=lambda x:' '.join(x.split())
    body=norm(content or '')
    texts=[norm(release_text(n)) for n in scope.xpath('.//p|.//td|.//th') if len(norm(release_text(n)))>12]
    missing=[s for s in texts if s not in body]
    return {'native_blocks':len(texts),'missing_blocks':len(missing),'missing_examples':missing[:3],
            'tail_present':all(s in body for s in texts[-3:]),'table_cells':len(scope.xpath('.//td|.//th'))}


async def main(args):
    http=PublicHttp();reader=IrBodyReader(http=http);tech=TechnologyHttp();body=TechnologyBodyReader(tech)
    slots=asyncio.Semaphore(2)
    specs=ir_endpoints()+[next(s for s in initial_endpoints() if s.endpoint_id=='orka.press')]
    native={};original=http.fetch
    async def capture(spec,**kwargs):
        result=await original(spec,**kwargs)
        if kwargs.get('url') and not kwargs.get('binary'):native[spec.endpoint_id]=result.body
        return result
    http.fetch=capture
    async def poll(s,round):
        async with slots:
            started=time.monotonic()
            try:
                c=await http.fetch(s);rows,_=ir_parse(s,c.body)
                emit(kind='listing',round=round,id=s.endpoint_id,status=c.status,count=len(rows),
                     seconds=round_seconds(started),latest_title=rows[0].title,latest_url=rows[0].url,
                     publication_basis=rows[0].publication_time_basis,cache=c.headers.get('cache-control'),age=c.headers.get('age'))
                if round==0 and args.bodies:
                    chosen=rows[:1]
                    extra=next((m for m in rows[1:] if re.search(r'financial|quarter|clinical|phase |results|financing',m.title or '',re.I)),None)
                    if extra and s.endpoint_id!='tngx.events':chosen.append(extra)
                    for m in chosen:
                        record=MediaEnrichmentRecord('bio6-acceptance','bio6-acceptance','corporate_ir_press_releases',s.owner_ticker,m.title,'',m.url)
                        r=await reader.extract(SimpleNamespace(message=m,binding=SimpleNamespace(ticker=s.owner_ticker)),record)
                        audit=native_audit(native.get(s.endpoint_id,'<div/>'),r.content,m.url) if r.extraction_method=='ir_public_http' else {}
                        emit(kind='body',id=s.endpoint_id,url=m.url,title=m.title,outcome=r.diagnostics.get('outcome'),
                             chars=len(r.content or ''),reason=r.reason,method=r.extraction_method,
                             publisher_published_at=r.diagnostics.get('publisher_published_at'),**audit)
            except Exception as e:emit(kind='error',round=round,id=s.endpoint_id,error=type(e).__name__+': '+str(e)[:240])
    async def industry(sid,index,round):
        async with slots:
            started=time.monotonic()
            try:
                s=SOURCES[sid];recipe=listing_recipes()[sid][index]
                c=await tech.fetch(recipe.url,s,method=recipe.method)
                rows=parse_listing(recipe,s,c.text,datetime.now(timezone.utc))
                emit(kind='listing',round=round,id=sid,status=c.status,count=len(rows),seconds=round_seconds(started),
                     latest_title=rows[0].title,latest_url=rows[0].url,publication_basis=rows[0].publication_time_basis,
                     cache=c.headers.get('cache-control'),age=c.headers.get('age'))
                if round==0 and args.bodies:
                    m=rows[0];source=next(z for z in initial_sources() if z.source_id==sid)
                    r=await body.extract(SimpleNamespace(source=source,message=m),MediaEnrichmentRecord('bio6','bio6',sid,'PHAR',m.title,'',m.url))
                    emit(kind='body',id=sid,url=m.url,outcome=r.diagnostics.get('outcome'),chars=len(r.content or ''),reason=r.reason)
            except Exception as e:emit(kind='error',round=round,id=sid,error=type(e).__name__+': '+str(e)[:240])
    try:
        for round in range(args.rounds):
            started=time.monotonic()
            await asyncio.gather(*(poll(s,round) for s in specs),industry('euronext_pharming',0,round),industry('fda_release',9,round))
            if round+1<args.rounds:await asyncio.sleep(max(0,args.interval-(time.monotonic()-started)))
    finally:
        await reader.close();await tech.close()


def round_seconds(started):return round(time.monotonic()-started,3)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rounds',type=int,default=1)
    parser.add_argument('--interval',type=float,default=20)
    parser.add_argument('--bodies',action='store_true')
    asyncio.run(main(parser.parse_args()))
