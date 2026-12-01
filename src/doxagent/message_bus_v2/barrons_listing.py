"""One assigned HTTP exit per ticker; independent native news channels."""
import asyncio
import copy
import time
from urllib.parse import quote

from .barrons_sources import CHANNELS, render_news_feeds
from .http_routes import HTTP_EGRESSES
from .schema import PollResult, AcquisitionFailure, sha256_text, utc_now


async def poll(adapter, context, url):
    from .industry_sources import parse_barrons_ticker_listing
    from .publisher_http import PublisherClients, source_http_scope
    from .poll_trace import REQUESTS
    if adapter._public_clients is None:
        adapter._public_clients=PublisherClients(session=adapter._public_session)
    route=(context.query_plan or {}).get('barrons_route','jp-standard-6')
    if route not in HTTP_EGRESSES:
        raise ValueError('unapproved Barrons route')
    events=REQUESTS.get()
    checkpoint=copy.deepcopy(context.checkpoint)
    all_messages, failures, validated = [], [], []
    observation={'route':route,'channels':{},'http_completed':0,'browser_attempted':0,'browser_completed':0,'fallback_budget_exhausted':0}
    deadline=time.monotonic()+42
    for channel in CHANNELS:
        detail={'http_status':None,'transport':None}
        observation['channels'][channel]=detail
        rows, ids = None, []
        try:
            api=('https://www.barrons.com/market-data/api/news?channel='+channel+
                 '&chartingSymbol=stock%2F%2F%2F'+quote(context.ticker.lower(),safe='')+
                 '&pageNumber=0&count=40&_='+str(time.time_ns()))
            async with source_http_scope(context.request_permit):
                response=await adapter._public_clients.request(('www.barrons.com',route),'GET',api,
                    proxy=HTTP_EGRESSES[route],timeout=min(8,max(.01,deadline-time.monotonic())),
                    allow_redirects=False,headers={'Cache-Control':'no-cache'})
            event=getattr(response,'bus_request_event',None)
            if event is not None:
                event.update(response_received_at=utc_now().isoformat(),status_code=response.status_code)
                ids=[event['physical_request_id']]
            detail['http_status']=response.status_code
            html=render_news_feeds([{'status':response.status_code,'text':response.text}],channels=[channel])
            rows=parse_barrons_ticker_listing(html,ticker=context.ticker,now=context.requested_at)
            detail['transport']='http'
            observation['http_completed']+=1
        except Exception as exc:
            detail['http_error']=type(exc).__name__
        if rows is None:
            try:
                if deadline-time.monotonic()<1 or adapter.browser is None:
                    observation['fallback_budget_exhausted']+=1
                    raise TimeoutError('Barrons fallback budget unavailable')
                observation['browser_attempted']+=1
                before=len(events or [])
                async with context.request_permit():
                    status,final,headers,html=await adapter.browser.get(url,
                        operation_id=context.poll_run_id+':barrons:'+channel,
                        recipe_ref='builtin:barrons_ticker@1',recipe_parameters={'channel':channel},
                        remaining_budget_ms=max(1,int((deadline-time.monotonic())*1000)))
                if status!=200:
                    raise RuntimeError('Barrons browser HTTP '+str(status))
                rows=parse_barrons_ticker_listing(html,ticker=context.ticker,now=context.requested_at)
                ids=[e['physical_request_id'] for e in (events[before:] if events is not None else [])
                     if e.get('status_code')==200 and e.get('response_received_at') and e.get('proof_basis')=='TRANSPORT_SEND']
                detail['transport']='browser'
                observation['browser_completed']+=1
            except Exception as exc:
                detail['browser_error']=(getattr(exc,'reason_code',None)
                    or getattr(getattr(exc,'result',None),'reason_code',None) or type(exc).__name__)
                failures.append(AcquisitionFailure(source_id=context.source.source_id,binding_id=context.binding.binding_id,
                    ticker=context.ticker,error_code='BARRONS_CHANNEL_FAILED',error_message=channel+':'+detail['browser_error'],
                    raw_hash=sha256_text(channel+':'+detail['browser_error']),original_payload={'channel':channel,'route':route}))
                continue
        proposed=copy.deepcopy(checkpoint)
        proposed.setdefault('channels',{})[channel]={'received_at':utc_now().isoformat(),'transport':detail['transport']}
        if context.on_page:
            await context.on_page(rows,checkpoint=proposed,validated_request_ids=ids)
        checkpoint=proposed
        all_messages.extend(rows)
        validated.extend(ids)
    return PollResult(messages=all_messages,failures=failures,next_checkpoint=checkpoint,
        window_done=not failures,window_coverage='PARTIAL' if failures else 'COMPLETE',
        acquisition_metadata={'listing_variant':'barrons','validated_request_ids':validated,'barrons_observation':observation})
