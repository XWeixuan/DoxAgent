"""One requested endpoint/route control, preserving method and parser."""
import argparse
import asyncio
import json
import time


async def main():
    from doxagent.settings import DoxAgentSettings
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.corporate_ir.schema import IrEndpointSpec
    from doxagent.message_bus_v2.corporate_ir.http import PublicHttp
    from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing
    from doxagent.message_bus_v2.schema import utc_now
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('endpoint');parser.add_argument('route',choices=['direct','sg-standard-1','us-standard-5'])
    args=parser.parse_args()
    repo=MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path,initialize=False)
    original=next(IrEndpointSpec.model_validate(e) for e in repo.get_source('corporate_ir_press_releases').default_parameters['endpoints'] if e['endpoint_id']==args.endpoint)
    spec=original.model_copy(update={'parser_parameters':{**original.parser_parameters,'http_route':args.route}})
    http=PublicHttp();start=time.monotonic()
    try:
        x=await http.fetch(spec)
        row={'at':utc_now().isoformat(),'endpoint':args.endpoint,'route':args.route,
             'method':spec.parser_parameters.get('http_method','GET'),'status':x.status,
             'ms':round((time.monotonic()-start)*1000),'retry_after':x.headers.get('retry-after')}
        if x.status==200:
            messages,_=parse_listing(spec,x.body,x.url);row['items']=len(messages)
        print(json.dumps(row))
    finally:await http.close()


if __name__=='__main__':asyncio.run(main())
