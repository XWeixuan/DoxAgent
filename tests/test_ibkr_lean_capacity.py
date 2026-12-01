import asyncio
import threading
import time
from types import SimpleNamespace
from contextvars import ContextVar
from doxagent.message_bus_v2.ibkr_news import IbkrNewsAdapter,IbkrNewsGateway,_observe_connection_send,_NEWS_SEND,_row_version
from doxagent.settings import DoxAgentSettings


def test_actual_news_socket_send_is_paced_and_never_sleeps_with_connection_lock():
    sent=[];lock=threading.Lock()
    c=SimpleNamespace(lock=lock,isConnected=lambda:True,socket=SimpleNamespace(send=lambda p:sent.append(time.perf_counter()) or len(p)))
    _observe_connection_send(c)
    for _ in range(3):c.sendMsg(b'frame')
    assert all(b-a>=.095 for a,b in zip(sent,sent[1:]))
    assert not lock.locked()


async def test_news_executor_is_independent_and_propagates_transport_context():
    adapter=IbkrNewsAdapter(DoxAgentSettings(_env_file=None),SimpleNamespace(close=lambda:None))
    token=_NEWS_SEND.set({'test':'present'})
    try:
        values=await asyncio.gather(*(adapter._sdk(lambda:(_NEWS_SEND.get()['test'],threading.current_thread().name)) for _ in range(25)))
        assert all(v[0]=='present' and v[1].startswith('ibkr-news-sdk') for v in values)
        assert adapter._sdk_executor._max_workers==24
    finally:_NEWS_SEND.reset(token);await adapter.close()


async def test_duplicate_version_downloads_once_across_tickers_but_new_revision_still_downloads():
    g=IbkrNewsGateway(DoxAgentSettings(_env_file=None));g._app=object();calls=[]
    def article(app,provider,identity,version=None):
        calls.append(version);time.sleep(.02);return 0,'Complete article body'
    g._article=article
    a=IbkrNewsAdapter(DoxAgentSettings(_env_file=None),g)
    row={'providerCode':'T','articleId':'one','time':1796138000,'headline':'Original'}
    async def complete(r):
        return [x async for x in a._complete_rows([r],g._app)]
    try:
        await asyncio.gather(complete(row),complete(dict(row)))
        assert len(calls)==1
        await complete({**row,'headline':'Revised'})
        assert len(calls)==2
        assert g._receive_tick('MU',row)
        assert not g._receive_tick('MU',dict(row))
        assert g._receive_tick('SNOW',dict(row))  # independent binding, shared BODY
        assert g._receive_tick('MU',{**row,'headline':'Revised'})
        recent={'T:one':'2026-12-01T15:00:00+00:00'}
        a._ack_rows('MU',[row],recent)
        assert [r['headline'] for r in g._stream['MU']]==['Revised']
        assert 'T:one' not in g._delivered['MU']
    finally:g._app=None;await a.close()
