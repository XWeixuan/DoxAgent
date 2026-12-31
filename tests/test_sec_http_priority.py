"""Contention checks at the shared HTTP budget, without live SEC traffic."""
import asyncio
import json
import time
import threading

import httpx
import pytest

from doxagent.message_bus_v2.sec_edgar.http import SecHttp, SecHttpError


@pytest.fixture(autouse=True)
def operator(monkeypatch):
    monkeypatch.setenv('SEC_USER_AGENT', 'DoxAgent ops@doxagent.test')


async def test_lists_cannot_book_ahead_of_target_index_or_body(tmp_path, monkeypatch):
    now=[1000.0]
    monkeypatch.setattr('doxagent.message_bus_v2.sec_edgar.http.time.time',lambda:now[0])
    async with httpx.AsyncClient() as client:
        listing=SecHttp(client=client,rate_root=tmp_path)
        index=SecHttp('latest',client=client,rate_root=tmp_path)
        body=SecHttp('body',client=client,rate_root=tmp_path)
        assert listing._reserve(priority=False)==(0,True)
        before=(tmp_path/'rate.json').read_bytes()
        # Even many queued ordinary polls neither reserve nor rewrite state.
        for _ in range(50):
            delay,reserved=listing._reserve(priority=False)
            assert delay==pytest.approx(1/9) and not reserved
        assert (tmp_path/'rate.json').read_bytes()==before
        assert index._reserve(priority=True)==pytest.approx((1/9,True))
        assert body._reserve(priority=True)==pytest.approx((2/9,True))
        now[0]+=1/9
        assert listing._reserve(priority=False)[1] is False
        now[0]+=2/9+.000001
        assert listing._reserve(priority=False)==(0,True)


async def test_actual_sends_put_target_requests_before_waiting_lists(tmp_path, monkeypatch):
    # Exercise the get() pacing/order independently of Windows msvcrt's
    # one-second blocking-lock retry. The real Linux cross-process lock is
    # exercised by the release acceptance probe.
    lock=threading.Lock()
    monkeypatch.setattr('doxagent.message_bus_v2.sec_edgar.http.locked',lambda _:lock)
    sent=[]
    async def handle(request):
        sent.append((request.url.path,time.monotonic()))
        return httpx.Response(200,content=b'ok')
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        listing=SecHttp(client=client,rate_root=tmp_path)
        index=SecHttp('latest',client=client,rate_root=tmp_path)
        body=SecHttp('body',client=client,rate_root=tmp_path)
        # Queue lists behind an already occupied budget. New targets arrive
        # later, rather than winning by simply being scheduled first.
        started=time.monotonic()
        (tmp_path/'rate.json').write_text(json.dumps({'global':time.time()+.5}))
        polls=[asyncio.create_task(listing.get(f'https://data.sec.gov/list/{i}')) for i in range(4)]
        await asyncio.sleep(.03)
        targets=[asyncio.create_task(index.get('https://www.sec.gov/target-index',priority=True)),
                 asyncio.create_task(body.get('https://www.sec.gov/target-body'))]
        await asyncio.wait_for(asyncio.gather(*polls,*targets),5)
        assert {p for p,_ in sent[:2]}=={'/target-index','/target-body'}
        assert len(sent)==6
        # One common paced budget; priority must not cause a second burst.
        assert sent[-1][1]-started>=.5+5/9-.05


async def test_target_index_bypasses_only_latest_list_cadence(tmp_path):
    calls=[]
    async def handle(request):
        calls.append(request.url.path)
        return httpx.Response(200,content=b'ok')
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        reader=SecHttp('latest',client=client,rate_root=tmp_path)
        reader._latest_at=time.monotonic()+60
        assert (await asyncio.wait_for(reader.get('https://www.sec.gov/index',priority=True),1))[0]==200
        ordinary=asyncio.create_task(reader.get('https://www.sec.gov/list'))
        try:
            await asyncio.sleep(.05)
            assert calls==['/index'] and not ordinary.done()
        finally:
            ordinary.cancel()
            with pytest.raises(asyncio.CancelledError):await ordinary
        # Priority still participates in global pacing.
        assert json.loads((tmp_path/'rate.json').read_text())['global']>0


async def test_cancelled_waiting_list_leaves_no_future_reservation(tmp_path):
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,content=b'ok'))) as client:
        reader=SecHttp(client=client,rate_root=tmp_path)
        reader._reserve(priority=True)
        # Deliberately reserve critical work in the future; cancel an ordinary
        # waiter while it is sleeping behind it, then inspect the common state.
        reader._reserve(priority=True)
        before=(tmp_path/'rate.json').read_bytes()
        pending=asyncio.create_task(reader.get('https://data.sec.gov/list'))
        await asyncio.sleep(.03)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):await pending
        assert (tmp_path/'rate.json').read_bytes()==before
        assert reader.slots._value==4


async def test_sec_denial_scoped_to_resource_across_lanes(tmp_path, monkeypatch):
    now = [1000.]
    monkeypatch.setattr('doxagent.message_bus_v2.sec_edgar.http.time.time', lambda: now[0])
    calls = []
    bad = 'https://data.sec.gov/submissions/CIK0000000001.json'

    def respond(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(403, headers={'Retry-After': '95'}, text='Forbidden')
        return httpx.Response(200, text='filing')

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        company, latest, body = [
            SecHttp(lane, client=client, rate_root=tmp_path)
            for lane in ('discovery', 'latest', 'body')
        ]
        with pytest.raises(SecHttpError, match='sec_http_403') as exc:
            await company.get(bad)
        assert exc.value.retry_seconds == 95
        now[0] += 61
        with pytest.raises(SecHttpError, match='sec_url_cooldown') as exc:
            await body.get(bad)
        assert exc.value.retry_seconds == 34
        for reader, url in (
            (company, bad.replace('1.json', '2.json')),
            (latest, 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent'),
            (body, 'https://www.sec.gov/Archives/edgar/data/2/example.htm'),
        ):
            now[0] += 1
            assert (await reader.get(url))[0] == 200
        assert len(calls) == 4
        now[0] += 32
        assert (await company.get(bad))[0] == 200
        assert 'denied' not in company._read_state()


@pytest.mark.parametrize('status,reason,headers', [
    (403, '<title>SEC.gov | Request Rate Threshold Exceeded</title>', {}),
    (403, 'Your Request Originates from an Undeclared Automated Tool', {}),
    (403, 'Forbidden', {'X-RateLimit-Remaining': '0'}),
    (429, '', {}),
])
async def test_sec_rate_denial_keeps_shared_wait(tmp_path, status, reason, headers):
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(status, headers=headers, text=reason)

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        body = SecHttp('body', client=client, rate_root=tmp_path)
        with pytest.raises(SecHttpError, match=f'sec_http_{status}') as exc:
            await body.get('https://www.sec.gov/Archives/edgar/data/2/example.htm')
        assert exc.value.retry_seconds == 60
        for lane in ('latest', 'discovery', 'body'):
            reader = SecHttp(lane, client=client, rate_root=tmp_path)
            with pytest.raises(SecHttpError, match='sec_rate_cooldown'):
                await reader.get('https://data.sec.gov/submissions/CIK0000000002.json')
        assert len(calls) == 1
