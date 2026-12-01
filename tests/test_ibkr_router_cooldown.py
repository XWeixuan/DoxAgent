from types import SimpleNamespace

from doxagent.ibkr_data_sources import DataSourceRouter, routed_tool
import pytest


def test_cooling_source_returns_retryable_tool_failure(monkeypatch):
    source = DataSourceRouter(
        [dict(name="ib", host="localhost", port=1, capabilities=["reference"])]
    )
    monkeypatch.setattr("doxagent.ibkr_data_sources.router", lambda settings: source)

    class Client:
        settings = None
        calls = 0

        def _failure(self, request, **kwargs):
            return SimpleNamespace(succeeded=False, error=SimpleNamespace(**kwargs))

        @routed_tool("reference")
        def call(self, request):
            self.calls += 1
            return self._failure(
                request, code="ibkr_gateway_unavailable", message="down", retryable=True
            )

    client = Client()
    assert not client.call(None).succeeded
    result = client.call(None)
    assert result.error.code == "ibkr_gateway_unavailable"
    assert result.error.retryable
    assert client.calls == 1


def test_one_news_request_failure_does_not_cool_healthy_endpoint(monkeypatch):
    from doxagent.message_bus_v2.ibkr_news import IbkrNewsGateway, NewsRequestTimeout
    from doxagent.settings import DoxAgentSettings
    from datetime import datetime, UTC
    source = DataSourceRouter([dict(name='live',host='localhost',port=7497,capabilities=['news'])])
    monkeypatch.setattr('doxagent.ibkr_data_sources.router',lambda _:source)
    gateway=IbkrNewsGateway(DoxAgentSettings(_env_file=None))
    gateway.close=lambda:None
    gateway._ensure=lambda:True
    def bad(*_):raise NewsRequestTimeout('one ticker')
    gateway._poll=bad
    now=datetime.now(UTC)
    with pytest.raises(NewsRequestTimeout):gateway.poll('ALM',now,now)
    assert source.failed_until == {}
    gateway._poll=lambda *_:([],{})
    assert gateway.poll('MU',now,now)[1]['data_source']=='live'


def test_true_news_disconnection_still_fails_over():
    from doxagent.message_bus_v2.ibkr_news import NewsRequestError
    source = DataSourceRouter([dict(name=n, host='localhost', port=1, capabilities=['news']) for n in ['paper','live']])
    def request(s):
        if s['name'] == 'paper':
            raise ConnectionError('socket disconnected')
        return 'completed'
    assert source.run('news', request) == 'completed'
    assert ('news', 'paper') in source.failed_until


def test_news_request_uses_documented_date_and_local_freshness_cutoff():
    import threading
    from datetime import datetime, UTC, timedelta
    from doxagent.message_bus_v2.ibkr_news import IbkrNewsGateway
    gateway = IbkrNewsGateway(SimpleNamespace(ibkr_tws_timeout_seconds=.1, ibkr_news_max_articles_per_poll=10))
    sent=[]
    app=SimpleNamespace(providers=[('DJ-N','Dow Jones')],errors=[],historical_events={},historical_rows={})
    def request(r, conid, providers, start, end, total, options):
        sent.append((start,end))
        app.historical_rows[r]=[{'_hasMore':False}]
        app.historical_events[r].set()
    app.reqHistoricalNews=request
    gateway._ensure=lambda:app
    gateway._subscribe=lambda *_:True
    gateway._conid=lambda *_:123
    now=datetime(2026,12,1,9,55,tzinfo=UTC)
    rows, metadata=gateway._poll('ALM',now-timedelta(hours=24),now)
    assert sent == [('', '2026-12-01 09:55:00')]
    assert rows == [] and metadata['has_more'] is False


def test_concurrent_news_tickers_share_one_endpoint_selection(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading, time
    from datetime import datetime, UTC
    from doxagent.message_bus_v2.ibkr_news import IbkrNewsGateway
    sources=DataSourceRouter([dict(name=n,host='localhost',port=p,capabilities=['news']) for n,p in [('paper',1),('live',2)]])
    monkeypatch.setattr('doxagent.ibkr_data_sources.router',lambda _:sources)
    from doxagent.settings import DoxAgentSettings
    gateway=IbkrNewsGateway(DoxAgentSettings(_env_file=None))
    attempts=[]
    connected=set()
    def ensure():
        port=gateway.settings.ibkr_tws_port
        if port not in connected:
            attempts.append(port);time.sleep(.01)
            if port==1:raise ConnectionError('paper offline')
            connected.add(port)
        return True
    gateway._ensure=ensure
    gateway.close=lambda:None
    gateway._poll=lambda ticker,*_:([ticker],{})
    now=datetime.now(UTC)
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=list(pool.map(lambda t:gateway.poll(t,now,now),['ALM','UAMY','SECZ','MU']))
    assert attempts == [1,2]
    assert all(meta['data_source']=='live' for _,meta in rows)
