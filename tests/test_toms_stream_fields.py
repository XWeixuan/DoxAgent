import asyncio
import tracemalloc
import gzip
from datetime import UTC,datetime
import httpx
import pytest
from doxagent.message_bus_v2.toms_rss import parser
from doxagent.message_bus_v2.industry_sources import parse_shared_feed
from doxagent.message_bus_v2.publisher_http import _HttpxSession,RESPONSE_LIMIT


def feed():
    return ('<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>'+''.join(
        f'<item><title>Actual article {i} 测试</title><guid>{i}</guid><link>https://www.tomshardware.com/news/{i}</link>'
        '<pubDate>Tue, 01 Dec 2026 10:00:00 GMT</pubDate><description><![CDATA[<p>Necessary summary</p>]]></description>'
        '<content:encoded><![CDATA['+'Full article '*3500+']]></content:encoded><fulltext><![CDATA['+'Full article '*3500+']]></fulltext></item>' for i in range(50))+'</channel></rss>').encode()


def test_fifty_articles_identical_without_full_html_allocations():
    raw=feed();options=dict(feed_url='https://www.tomshardware.com/feeds/all',publisher="Tom's Hardware",language='en',now=datetime.now(UTC))
    tracemalloc.start();old=parse_shared_feed(raw.decode(),**options);old_peak=tracemalloc.get_traced_memory()[1];tracemalloc.stop()
    tracemalloc.start();p=parser()
    for i in range(0,len(raw),4096):p.feed(raw[i:i+4096])
    compact=p.close();new=parse_shared_feed(compact,**options);new_peak=tracemalloc.get_traced_memory()[1];tracemalloc.stop()
    assert len(new)==len(old)==50
    assert [(m.external_id,m.url,m.published_at,m.summary) for m in new]==[(m.external_id,m.url,m.published_at,m.summary) for m in old]
    assert new_peak<old_peak/2 and len(compact)<len(raw)/10


class Stream(httpx.AsyncByteStream):
    def __init__(self,raw):self.raw=raw;self.closed=False
    async def __aiter__(self):
        for i in range(0,len(self.raw),8192):yield self.raw[i:i+8192]
    async def aclose(self):self.closed=True


async def test_actual_http_stream_uses_decoded_limit_and_closes_on_parse_error():
    original=feed();stream=Stream(gzip.compress(original));session=_HttpxSession({'transport':httpx.MockTransport(lambda r:httpx.Response(200,headers={'Content-Encoding':'gzip'},stream=stream))})
    token=RESPONSE_LIMIT.set(8*1024*1024)
    try:
        r=await session.request('GET','https://www.tomshardware.com/feed',toms_rss_fields_only=True)
        assert r.content==b'' and r.extensions['xml_decompressed_bytes']==len(original)
        assert stream.closed and '<content:encoded>' not in r.extensions['compact_rss']
    finally:RESPONSE_LIMIT.reset(token);await session.close()
    for raw,limit in [(b'<rss><channel>'+b'a'*1024,100),(b'<html>refused</html>',100)]:
        stream=Stream(raw);session=_HttpxSession({'transport':httpx.MockTransport(lambda r:httpx.Response(200,stream=stream))})
        token=RESPONSE_LIMIT.set(limit)
        try:
            with pytest.raises(ValueError):
                await session.request('GET','https://www.tomshardware.com/feed',toms_rss_fields_only=True)
            assert stream.closed
        finally:RESPONSE_LIMIT.reset(token);await session.close()


async def test_cancelled_feed_releases_stream():
    entered=asyncio.Event()
    class Waiting(Stream):
        async def __aiter__(self):
            yield b'<rss><channel>'
            entered.set()
            await asyncio.Event().wait()
    stream=Waiting(b'');session=_HttpxSession({'transport':httpx.MockTransport(lambda r:httpx.Response(200,stream=stream))})
    task=asyncio.create_task(session.request('GET','https://www.tomshardware.com/feed',toms_rss_fields_only=True))
    await entered.wait();task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):await task
        assert stream.closed
    finally:await session.close()
