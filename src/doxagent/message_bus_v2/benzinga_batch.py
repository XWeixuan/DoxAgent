"""Bounded native query union, with independently committed branch cursors."""
import asyncio
import copy
from datetime import datetime, UTC, timedelta
import time
import httpx


def merge_row(previous, current):
    from .adapters import _datetime_or_none
    stamp = lambda r: _datetime_or_none(r.get('updated') or r.get('created')) or datetime.min.replace(tzinfo=UTC)
    older, newer = (previous, current) if stamp(current) >= stamp(previous) else (current, previous)
    merged = {**older, **{k:v for k,v in newer.items() if v is not None and v != ''}}
    stocks = {}
    for row in (older, newer):
        for stock in row.get('stocks') or []:
            key = stock.get('name') if isinstance(stock, dict) else str(stock)
            stocks[key] = stock
    merged['stocks'] = list(stocks.values())
    return merged


async def poll(adapter, context):
    from .adapters import _rows, _benzinga_row_has_ticker, _datetime_or_none, _require
    from .poll_trace import REQUESTS
    from .schema import canonical_json, sha256_text, PollResult
    tickers = sorted((context.query_plan or {}).get('benzinga_tickers') or [context.ticker])
    if not 1 <= len(tickers) <= 5:
        raise ValueError('Benzinga batch must contain one to five tickers')
    scope = sha256_text(canonical_json([tickers, context.binding.source_parameters, bool(context.window_cutoff)]))
    cp = copy.deepcopy(context.checkpoint) if context.checkpoint.get('benzinga_batch') == scope else {'benzinga_batch': scope, 'branches': {}}
    # Rebuilt batches inherit only the common proven branch frontier. No page
    # offset from a different ticker set is transferable.
    if not cp['branches'] and not context.window_cutoff:
        for kind, since in (context.query_plan or {}).get('benzinga_branch_since', {}).items():
            cp['branches'][kind] = {'since': since, 'page': 0}
    start = context.window_start or context.requested_at - timedelta(days=30)
    cutoff = context.window_cutoff or context.requested_at
    parent = REQUESTS.get()
    rows_by_id, failures, validated, done = {}, [], [], {}
    retries = []
    commit_lock = asyncio.Lock()
    deadline = time.monotonic() + 35
    async def branch(kind):
        progress = cp['branches'].get(kind, {})
        if progress.get('done') and context.window_cutoff:
            done[kind] = True
            return
        since = progress.get('since', start.isoformat())
        frozen = progress.get('until', cutoff.isoformat())
        end = datetime.fromisoformat(frozen)
        page = int(progress.get('page', 0))
        records = []
        token = REQUESTS.set(records)
        try:
            while time.monotonic() < deadline:
                try:
                    data = await adapter._json(context, adapter.settings.benzinga_news_base_url.rstrip('/')+'/api/v2/news',
                        params={'token': _require(adapter.settings.benzinga_api_key, 'BENZINGA_API_KEY'),
                                'pageSize': 25, 'page': page, 'displayOutput': 'full', 'sort': 'updated:asc',
                                kind: ','.join(tickers), 'updatedSince': int(datetime.fromisoformat(since).timestamp())},
                        headers={'accept':'application/json'})
                finally:
                    if parent is not None:
                        parent.extend(records)
                ids = [r['physical_request_id'] for r in records if r.get('response_received_at') and r.get('status_code') == 200 and r.get('proof_basis') == 'TRANSPORT_SEND']
                records.clear()
                raw = _rows(data)
                reached = any((t := _datetime_or_none(r.get('updated') or r.get('created'))) and t > end for r in raw)
                tail = len(raw) < 25 or reached
                next_progress = ({'since': frozen, 'page': 0} if tail and not context.window_cutoff else
                                 {'since': since, 'until': frozen, 'page': page+1, 'done': tail})
                async with commit_lock:
                    changed = []
                    for r in raw:
                        stamp = _datetime_or_none(r.get('updated') or r.get('created'))
                        if stamp and stamp > end:
                            continue
                        if not any(_benzinga_row_has_ticker(r,t) for t in tickers):
                            continue
                        key = str(r.get('id') or r.get('url'))
                        merged = merge_row(rows_by_id[key],r) if key in rows_by_id else r
                        if rows_by_id.get(key) != merged:
                            rows_by_id[key] = merged
                            changed.append(merged)
                    result = adapter._rows(context, changed, query_mode='batch_tickers_topics')
                    proposed = copy.deepcopy(cp)
                    proposed['branches'][kind] = next_progress
                    if context.on_page:
                        await context.on_page(result.messages, checkpoint=proposed, validated_request_ids=ids)
                    cp['branches'][kind] = next_progress
                    failures.extend(result.failures)
                    validated.extend(ids)
                if tail:
                    done[kind] = True
                    return
                page += 1
            failures.append(adapter._failure(context,'benzinga_query_pending',kind+' pagination will continue',{}))
        except httpx.HTTPStatusError as exc:
            from doxagent.content_enrichment.transport import retry_after
            status = exc.response.status_code
            delay = retry_after(exc.response.headers.get('retry-after'))
            if status == 429:
                delay = max(60, delay or 0)
            if delay is not None:
                retries.append(datetime.now(UTC) + timedelta(seconds=delay))
            failures.append(adapter._failure(context, 'HTTP_RATE_LIMIT' if status == 429 else
                'BENZINGA_HTTP_' + str(status), kind + ':HTTP ' + str(status),
                {'http_status': status, 'retry_after_seconds': delay}))
        except Exception as exc:
            # No token or full request URL in durable error details.
            failures.append(adapter._failure(context,'benzinga_query_failed',kind+':'+type(exc).__name__,{}))
        finally:
            REQUESTS.reset(token)
    await asyncio.gather(branch('tickers'),branch('topics'))
    result = adapter._rows(context,list(rows_by_id.values()),query_mode='batch_tickers_topics')
    return result.model_copy(update={'failures':failures,'next_checkpoint':cp,
        'site_access_retry_not_before':max(retries) if retries else None,
        'window_done':len(done)==2,'window_coverage':'UNKNOWN' if len(done)==2 else 'PARTIAL',
        'acquisition_metadata':{**result.acquisition_metadata,'validated_request_ids':validated,
                                'benzinga_tickers':tickers,'query_branches_done':sorted(done)}})


def common_branch_frontiers(states):
    """Only carry coverage established by every member; unfinished pages replay."""
    result = {}
    if not states or not all(s.get('bootstrap_complete') for s in states):
        return result
    for kind in ('tickers', 'topics'):
        branches = [s.get('checkpoint', {}).get('branches', {}).get(kind, {}) for s in states]
        if all(b.get('since') for b in branches):
            try:
                result[kind] = min(datetime.fromisoformat(b['since']) for b in branches).isoformat()
            except (ValueError, TypeError):
                pass
    return result
