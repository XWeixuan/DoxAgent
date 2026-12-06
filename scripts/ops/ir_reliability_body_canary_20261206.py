"""Finite public LISTING/BODY verification; never ingest, publish or save results."""
import argparse
import asyncio
import json
from types import SimpleNamespace


async def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.corporate_ir.schema import IrEndpointSpec
    from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
    from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
    from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('endpoints',nargs='+')
    parser.add_argument('--route',choices=['sg-standard-1','us-standard-5'])
    args=parser.parse_args()
    if len(args.endpoints)>12:raise ValueError('Finite verification only')
    repo=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    specs={e['endpoint_id']:IrEndpointSpec.model_validate(e)
           for e in repo.get_source('corporate_ir_press_releases').default_parameters['endpoints']}
    http=PublicHttp();reader=IrBodyReader(http)
    try:
        for key in args.endpoints:
            spec=specs[key]
            if args.route:
                spec=spec.model_copy(update={'parser_parameters':{**spec.parser_parameters,'http_route':args.route}})
            try:
                listing=await http.fetch(spec)
                row={'endpoint':key,'route':spec.parser_parameters.get('http_route','direct'),
                     'body_route':spec.parser_parameters.get('body_http_route') or spec.parser_parameters.get('http_route','direct'),
                     'listing_status':listing.status}
                if listing.status==200:
                    messages,_=parse_listing(spec,listing.body,listing.url);row['items']=len(messages)
                    if messages:
                        m=messages[0];job=SimpleNamespace(message=m,binding=SimpleNamespace(ticker=spec.owner_ticker))
                        record=MediaEnrichmentRecord('ir-read-only','ir-read-only','corporate_ir_press_releases',spec.owner_ticker,m.title,'',m.url)
                        result=await reader.extract(job,record)
                        row.update(article_url=m.url,title=m.title,body_status=result.http_status,
                            outcome=result.diagnostics.get('outcome'),reason=result.reason,
                            chars=len(result.content or ''),method=result.extraction_method,final_url=result.final_url)
                print(json.dumps(row),flush=True)
            except Exception as exc:
                print(json.dumps({'endpoint':key,'error':type(exc).__name__,'detail':str(exc)[:250]}),flush=True)
    finally:await reader.close()


if __name__=='__main__':asyncio.run(main())
