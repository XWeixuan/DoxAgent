import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from doxagent.message_bus_v2.publisher_http import PublisherClients, publisher_operation_capacity


@pytest.mark.asyncio
async def test_serial_conversation_reuses_one_slot_but_child_cannot_borrow_it(monkeypatch):
    budget=asyncio.Semaphore(1)
    monkeypatch.setattr('doxagent.message_bus_v2.publisher_http.http_budget',lambda role:budget)
    session=SimpleNamespace(request=AsyncMock(return_value=SimpleNamespace(status_code=200)))
    clients=PublisherClients(session=session)
    async def child():
        return await clients.request(('publisher','direct'),'GET','https://example.com/child')
    async with publisher_operation_capacity():
        async with asyncio.timeout(.5):
            await clients.request(('publisher','direct'),'GET','https://example.com/a')
            await clients.request(('publisher','direct'),'GET','https://example.com/b')
        task=asyncio.create_task(child())
        await asyncio.sleep(.03)
        assert session.request.await_count==2
        assert not task.done()
    await asyncio.wait_for(task,.5)
    assert session.request.await_count==3
    assert budget._value==1


@pytest.mark.asyncio
async def test_cancelled_operation_returns_global_capacity(monkeypatch):
    budget=asyncio.Semaphore(1)
    monkeypatch.setattr('doxagent.message_bus_v2.publisher_http.http_budget',lambda role:budget)
    entered=asyncio.Event()
    async def run():
        async with publisher_operation_capacity():
            entered.set()
            await asyncio.Event().wait()
    task=asyncio.create_task(run());await entered.wait();task.cancel()
    with pytest.raises(asyncio.CancelledError):await task
    assert budget._value==1
