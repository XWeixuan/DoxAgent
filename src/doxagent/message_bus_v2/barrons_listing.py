"""One assigned HTTP exit per ticker; independent native news channels."""
import asyncio
import copy
import time
from urllib.parse import quote

from .barrons_sources import CHANNELS, render_news_feeds
from .http_routes import HTTP_EGRESSES
from .execution_capacity import ENABLED, sized
from .schema import PollResult, AcquisitionFailure, sha256_text, utc_now


def ordered_routes(ticker, routes):
    """Membership changes in other tickers never move this ticker's exit."""
    if len(routes) not in (2, 3, 4) or len(set(routes)) != len(routes) or any(r not in HTTP_EGRESSES for r in routes):
        raise ValueError('Barrons requires two to four distinct approved exits')
    routes=sorted(routes)
    first=int(sha256_text('barrons:'+ticker.upper()), 16) % len(routes)
    primary=routes.pop(first)
    return [primary, *sorted(routes, key=lambda r: sha256_text(ticker.upper()+':'+r), reverse=True)]


def _exit_limiter(adapter, context, route):
    """Reuse joint admission: one-second exit pacing plus the original source slots."""
    from .publisher_http import source_http_scope
    from .scheduler import SchedulerGroupLimiter
    parent=getattr(context.request_permit, '__self__', None)
    if not isinstance(parent, SchedulerGroupLimiter):
        return None
    limiters=getattr(adapter, '_barrons_exit_limiters', None)
    if limiters is None:
        limiters=adapter._barrons_exit_limiters={}
    if route not in limiters:
        import os
        # Explicit publisher-specific pacing can constrain a real access limit
        # without shrinking the new shared execution/admission architecture.
        exit_gap=max(sized(1.0,.4),float(os.environ.get('DOXAGENT_SOURCE_BARRONS_EXIT_INTERVAL_SECONDS','0')))
        limiter=SchedulerGroupLimiter(parent.constraints.model_copy(update={
            'minimum_request_gap_seconds':max(exit_gap,parent.constraints.minimum_request_gap_seconds)}),
            on_request=parent._on_request)
        limiter.cost=parent.cost
        limiters[route]=limiter
    return limiters[route]


def exit_permit(adapter, context, route):
    from .publisher_http import source_http_scope
    limiter=_exit_limiter(adapter,context,route)
    if limiter is None:return source_http_scope(context.request_permit)
    return source_http_scope(limiter.permit,context.request_permit.__self__._semaphore)


def available_exit(adapter, context, routes):
    from .publisher_http import admission_delay
    limiters=[_exit_limiter(adapter,context,route) for route in routes]
    if any(limiter is None for limiter in limiters):return routes[0]
    return min(enumerate(routes),key=lambda pair:(admission_delay(limiters[pair[0]]),pair[0]))[1]


def _etag(headers):
    value = headers.get('etag', headers.get('ETag', ''))
    if (isinstance(value, str) and len(value) <= 1024
            and value.startswith(('"', 'W/"')) and value.endswith('"')
            and not any(ord(c) < 32 or ord(c) == 127 for c in value)):
        return value
    return None


async def poll(adapter, context, url):
    from .industry_sources import parse_barrons_ticker_listing
    from .publisher_http import PublisherClients, source_http_scope
    from .poll_trace import REQUESTS
    if adapter._public_clients is None:
        adapter._public_clients=PublisherClients(session=adapter._public_session)
    plan = context.query_plan or {}
    route=plan.get('barrons_route','jp-standard-6')
    if route not in HTTP_EGRESSES:
        raise ValueError('unapproved Barrons route')
    events=REQUESTS.get()
    checkpoint=copy.deepcopy(context.checkpoint)
    routes=plan.get('barrons_routes') or [route]
    if ENABLED:
        import os
        configured=os.environ.get('DOXAGENT_SOURCE_BARRONS_HTTP_ROUTES','sg-standard-1,de-standard-1,tr-standard-1,jp-standard-6').split(',')
        routes=ordered_routes(context.ticker,configured)
        route=routes[0]
    if any(r not in HTTP_EGRESSES for r in routes):
        raise ValueError('unapproved Barrons route')
    now=context.requested_at.timestamp()
    # One ticker's refusal does not prove that exit is denied for every ticker.
    # Discard the first rollout's over-broad shared-route checkpoint.
    checkpoint.pop('barrons_route_health', None)
    health={r:(checkpoint.get('barrons_ticker_routes', {}).get(r, {}).get('retry_at') or 0) for r in routes}
    initial_available=[r for r in routes if health.get(r, 0)<=now]
    checkpoint.pop('barrons_active_route', None)
    checkpoint['barrons_ticker_routes']={r:{'retry_at':health.get(r, 0)} for r in routes}
    all_messages, failures, validated = [], [], []
    observation={'route':route,'channels':{},'http_completed':0,'browser_attempted':0,'browser_completed':0,'fallback_budget_exhausted':0}
    deadline=time.monotonic()+42
    for index,channel in enumerate(CHANNELS):
        # One native channel per exit: all tickers together still send exactly
        # 19/20 requests/sec/exit, independent of hash skew in the ticker roster.
        candidates=routes[index%len(routes):]+routes[:index%len(routes)]
        available=initial_available if len(routes)==1 else [r for r in candidates if health.get(r, 0)<=now]
        route=available_exit(adapter,context,available) if available else candidates[0]
        detail={'http_status':None,'transport':None,'route':route}
        observation['channels'][channel]=detail
        rows, ids = None, []
        validators=checkpoint.setdefault('barrons_http_validators', {})
        next_validator=None
        try:
            if not available:
                detail['retry_at']=min(health[r] for r in routes)
                raise RuntimeError('barrons_exits_cooling')
            api_base=('https://www.barrons.com/market-data/api/news?channel='+channel+
                 '&chartingSymbol=stock%2F%2F%2F'+quote(context.ticker.lower(),safe='')+
                 '&pageNumber=0&count=40')
            api=api_base+'&_='+str(time.time_ns())
            signature=sha256_text(repr(('barrons-native-v1',api_base,route,
                context.source.version,context.binding.binding_id,context.binding.version)))
            previous=validators.get(channel) or {}
            headers={'Cache-Control':'no-cache'}
            # Validators are committed with the successfully consumed listing,
            # never from a HEAD, an unparsed response, or a browser fallback.
            if (not context.is_bootstrap and not context.is_gap_recovery
                    and previous.get('signature')==signature and _etag(previous)):
                headers['If-None-Match']=previous['etag']
            async with exit_permit(adapter, context, route):
                response=await adapter._public_clients.request(('www.barrons.com',route),'GET',api,
                    proxy=HTTP_EGRESSES[route],timeout=min(8,max(.01,deadline-time.monotonic())),
                    allow_redirects=False,headers=headers)
            event=getattr(response,'bus_request_event',None)
            if event is not None:
                event.update(response_received_at=utc_now().isoformat(),status_code=response.status_code)
                ids=[event['physical_request_id']]
            detail['http_status']=response.status_code
            if response.status_code in (403, 429):
                from doxagent.content_enrichment.transport import retry_after
                delay=retry_after(getattr(response, 'headers', {}).get('retry-after')) or 0
                health[route]=max(health.get(route, 0), now+max(300 if response.status_code==429 else 60, delay))
                checkpoint['barrons_ticker_routes'][route]={'retry_at':health[route]}
            if response.status_code==304 and 'If-None-Match' in headers:
                rows=[]
                next_validator=previous
                detail['not_modified']=True
            else:
                html=render_news_feeds([{'status':response.status_code,'text':response.text}],channels=[channel])
                rows=parse_barrons_ticker_listing(html,ticker=context.ticker,now=context.requested_at)
                etag=_etag(getattr(response,'headers',{}))
                if etag:
                    next_validator={'signature':signature,'etag':etag}
            detail['transport']='http'
            observation['http_completed']+=1
        except Exception as exc:
            detail['http_error']=type(exc).__name__
        # A failed HTTP attempt cannot establish/retain a baseline through Chrome.
        validators.pop(channel, None)
        if rows is None:
            try:
                # Do not turn a known denied exit into three Chrome requests,
                # or burst the same channels onto every alternative this tick.
                if not available or (len(routes)>1 and health.get(route, 0)>now):
                    detail['retry_at']=health.get(route)
                    raise RuntimeError('barrons_exit_cooling')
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
                    or getattr(getattr(exc,'result',None),'reason_code',None)
                    or ('http_'+str(detail['http_status'])+'_exit_cooling' if detail.get('retry_at') else type(exc).__name__))
                failures.append(AcquisitionFailure(source_id=context.source.source_id,binding_id=context.binding.binding_id,
                    ticker=context.ticker,error_code='BARRONS_CHANNEL_FAILED',error_message=channel+':'+detail['browser_error'],
                    raw_hash=sha256_text(channel+':'+detail['browser_error']),original_payload={'channel':channel,'route':route,
                        'http_status':detail['http_status'],'retry_at':detail.get('retry_at')}))
                continue
        proposed=copy.deepcopy(checkpoint)
        if next_validator is not None:
            proposed['barrons_http_validators'][channel]=next_validator
        proposed.setdefault('channels',{})[channel]={'received_at':utc_now().isoformat(),'transport':detail['transport']}
        if context.on_page:
            await context.on_page(rows,checkpoint=proposed,validated_request_ids=ids)
        checkpoint=proposed
        all_messages.extend(rows)
        validated.extend(ids)
    used={detail['route'] for detail in observation['channels'].values()}
    observation['route']=next(iter(used)) if len(used)==1 else 'mixed'
    return PollResult(messages=all_messages,failures=failures,next_checkpoint=checkpoint,
        window_done=not failures,window_coverage='PARTIAL' if failures else 'COMPLETE',
        acquisition_metadata={'listing_variant':'barrons','validated_request_ids':validated,'barrons_observation':observation})
