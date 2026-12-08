"""Finite original-adapter controls. No ingestion, configuration or news writes."""
import argparse
import asyncio
from dataclasses import replace
from datetime import datetime, timezone
import json
from lxml import html
import time


async def main():
    from doxagent.message_bus_v2.public_listing import RECIPES,parse_listing,ListingAdapter
    from doxagent.message_bus_v2.technology_sources import TechnologyHttp,TechnologySource
    from doxagent.message_bus_v2.space_http import fetch_listing as space_fetch
    from urllib.parse import urlsplit
    p=argparse.ArgumentParser();p.add_argument('source');p.add_argument('--route');p.add_argument('--index',type=int);a=p.parse_args()
    http=TechnologyHttp();adapter=ListingAdapter(None,http)
    try:
        for index,recipe in enumerate(RECIPES[a.source]):
            if a.index is not None and index!=a.index:continue
            if a.route:recipe=replace(recipe,route=a.route)
            host=urlsplit(recipe.url).hostname.removeprefix('www.')
            spec=TechnologySource(a.source,a.source,host,(recipe.url,),(),route=recipe.route,transport=recipe.transport)
            start=time.monotonic();row={'source':a.source,'index':index,'route':recipe.route,'url':recipe.url,'method':recipe.method}
            try:
                if recipe.parser.startswith('space_'):
                    c=await space_fetch(adapter,recipe,spec,{},None)
                else:
                    c=await http.fetch(recipe.url,spec,method=recipe.method,
                        **({'form_body':{'sc_section_code':'S1N2','view_type':'sm'}}if recipe.parser=='thelec'else{}))
                row.update(status=c.status,final_url=c.url,chars=len(c.text),retry_after=c.headers.get('retry-after'))
                if c.status==200:
                    try:
                        rows=parse_listing(recipe,spec,c.text,datetime.now(timezone.utc));row.update(items=len(rows),sample_url=rows[0].url if rows else None)
                    except Exception as e:
                        row['parse_error']=str(e)
                        try:
                            d=html.fromstring(c.text);row.update(title=d.xpath('string(//title)')[:150],article_count=len(d.xpath('//article')),time_count=len(d.xpath('//time')),links=[x for x in d.xpath('//a/@href')if '/press/press-releases/'in x][:3],selected=d.xpath('//input[@checked]/@value'))
                        except Exception:pass
            except Exception as e:row.update(error=type(e).__name__,detail=str(e)[:180])
            row['ms']=round((time.monotonic()-start)*1000);print(json.dumps(row),flush=True)
    finally:await http.close()


if __name__=='__main__':asyncio.run(main())
