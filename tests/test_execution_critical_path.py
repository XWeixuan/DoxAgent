"""Critical path regression with isolated SQLite and deterministic broker callbacks."""
import asyncio
import json
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import pytest
from tests.test_trade_execution_shared_equity import setup_shared
from tests.test_trade_sync_protocol import snapshot_session
from doxagent.persistent_runtime_v2.calendar import MarketCalendar
from doxagent.trade_execution.ibkr_session import IbkrSession
from tests.test_trade_execution import profile


def entry(tmp_path):
    clock, repo, rev, executor, broker = setup_shared(tmp_path)
    clock.value = datetime(2026,12,16,12,tzinfo=UTC)
    def admit(ticker):
        identity = "trade:"+ticker
        repo.admit(dict(intent_id=identity,ticker=ticker,status="READY",released_at=clock().isoformat(),
            expires_at=(clock()+timedelta(hours=1)).isoformat(),trade=dict(decision="LONG"),
            execution_pin=dict(revision=rev,profile=repo.profile_payload(rev))))
        return repo.require("jobs", identity+":entry")
    first=admit("MU")
    broker.resident_account=True
    broker.connection_generation=1
    sync=broker.sync
    calls=[]
    def snapshot():
        calls.append(clock())
        return dict(sync(),connection_generation=broker.connection_generation)
    broker.sync=snapshot
    broker.resident_snapshot=lambda:dict(sync(),connection_generation=broker.connection_generation)
    return clock,repo,executor,broker,first,admit,calls


@pytest.mark.parametrize("age", [0,1.1,179,196,600])
def test_idle_stream_does_not_expire_with_full_snapshot(tmp_path,age):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    async def run():
        await e.entry_snapshot(b,j)
        clock.advance(age)
        v=await e.entry_snapshot(b,j,final=True)
        assert v["source"]=="STREAM"
        assert len(calls)==1
    asyncio.run(run())


def test_concurrent_intent_reuses_covered_sync_and_submit_invalidates(tmp_path):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    async def run():
        await e.entry_snapshot(b,j)
        clock.advance(2)
        second=admit("BE")
        await e.entry_snapshot(b,second) # lock-outside preparation reuses
        assert len(calls)==1
        await e.entry_snapshot(b,j,final=True) # covers release of BE
        assert len(calls)==2
        await e.entry_snapshot(b,second,final=True)
        assert len(calls)==2
        e.entry_risks[j["account"]]=1 # actual submit
        await e._sync(b,j["account"],force=True) # existing submit reconciliation
        await e.entry_snapshot(b,second,final=True)
        assert len(calls)==3
    asyncio.run(run())


@pytest.mark.parametrize("fault",["generation","quantity","invalid","risk"])
def test_stream_fault_requires_one_full(tmp_path,fault):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    async def run():
        await e.entry_snapshot(b,j)
        if fault=="generation":b.connection_generation=2
        if fault=="quantity":b.positions[1]=3
        if fault=="invalid":b.resident_snapshot=lambda:None
        if fault=="risk":e.entry_risks[j["account"]]=1
        result = await e.entry_snapshot(b,j,final=True)
        assert result["connection_generation"] == b.connection_generation
        assert len(calls)==2
    asyncio.run(run())


def test_order_replay_and_fee_change_are_atomic_and_skip_writes(tmp_path,monkeypatch):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    from tests.test_trade_execution import run_job
    b.resident_account=False
    asyncio.run(run_job(e,repo,clock,j["id"]))
    with repo.transaction(write=False) as db:
        rows=[dict(r) for r in db.execute("SELECT * FROM te_events WHERE kind='order'")]
        fill=json.loads(db.execute("SELECT payload FROM te_fills LIMIT 1").fetchone()[0])
    fee=dict(exec_id=fill["exec_id"],commission="1",currency="USD")
    repo.apply_fee(j["account"],fee)
    original=repo.transaction
    writes=[]
    def tracked(**kw):
        if kw.get("write",True):writes.append(1)
        return original(**kw)
    monkeypatch.setattr(repo,"transaction",tracked)
    for row in rows:repo.apply_order(row["account"],json.loads(row["payload"]))
    assert writes==[]
    assert repo.apply_fee(j["account"],fee) is False
    assert writes==[]
    repo.apply_fee(j["account"],dict(fee,commission="2"))
    assert len(writes)==1


def test_calendar_missing_default_and_current_transaction(tmp_path):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    cal=MarketCalendar(repo.journal)
    with repo.transaction() as db:
        view=cal.for_transaction(db)
        assert view._get("calendar_overrides","missing") is None
        assert view._get("calendar_overrides","missing",{})=={}
        db.execute("INSERT INTO runtime_values VALUES('calendar_overrides','new',?)", (json.dumps({"is_session":False}),))
        assert view._get("calendar_overrides","new") == {"is_session":False}


def test_funds_maintenance_refreshes_without_full_history():
    session,calls,_=snapshot_session()
    session.resident_account=True
    session.connect()
    session.account_stream_valid=True
    session.account_checked=time.monotonic()-186
    session.account_values={"AccountReady":"true"}
    request=session.app.reqAccountUpdates
    def account_request(subscribe, account):
        if subscribe:
            session.account_loading["AccountReady"]="true"
            session.account_values=session.account_loading
            session.account_loading=None
        return request(subscribe, account)
    session.app.reqAccountUpdates=account_request
    session.refresh_account()
    assert calls==["connect","account"]
    assert session.account_stream_valid
    assert time.monotonic()-session.account_checked < 1


def test_previous_app_cannot_update_account_and_time_does_not_extend_repeated_value():
    session=IbkrSession(profile())
    old=session._make_app()
    new=session._make_app()
    session.app=new
    session.healthy=True
    session.resident_account=True
    session.account_stream_valid=True
    session.account_checked=1
    old.updateAccountValue("AccountReady","false","",session.profile.expected_account_id)
    old.connectionClosed()
    assert session.healthy and session.account_stream_valid
    new.updateAccountTime("12:00")
    at=session.account_checked
    new.updateAccountTime("12:00")
    assert session.account_checked==at
    new.updateAccountValue("AccountReady","false","",session.profile.expected_account_id)
    assert session.resident_snapshot() is None


def test_funds_refresh_keeps_previous_complete_snapshot_until_end():
    session=IbkrSession(profile())
    app=session._make_app()
    session.app=app
    session.healthy=session.resident_account=session.account_stream_valid=True
    session.account_checked=time.monotonic()
    session.account_values={"AccountReady":"true","AvailableFunds":{"value":"100","currency":"USD"}}
    session.account_loading={}
    app.updateAccountValue("AvailableFunds","50","USD",session.profile.expected_account_id)
    assert session.resident_snapshot()["account_values"]["AvailableFunds"]["value"]=="100"
    app.updateAccountValue("AccountReady","true","",session.profile.expected_account_id)
    app.accountDownloadEnd(session.profile.expected_account_id)
    assert session.resident_snapshot()["account_values"]["AvailableFunds"]["value"]=="50"
    assert session.account_loading is None


def test_fee_failure_rolls_back_fee_and_replay_can_refresh(tmp_path,monkeypatch):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    from tests.test_trade_execution import run_job
    import doxagent.exit_strategy.repository as books
    b.resident_account=False
    asyncio.run(run_job(e,repo,clock,j["id"]))
    with repo.transaction(write=False) as db:
        fill=json.loads(db.execute("SELECT payload FROM te_fills LIMIT 1").fetchone()[0])
    fee=dict(exec_id=fill["exec_id"],commission="3",currency="USD")
    old=books.refresh_books
    monkeypatch.setattr(books,"refresh_books",lambda *a:(_ for _ in ()).throw(RuntimeError("interrupted")))
    with pytest.raises(RuntimeError):
        repo.apply_fee(j["account"],fee)
    assert repo.journal.get("execution_fees",j["account"]+":"+fee["exec_id"]) is None
    monkeypatch.setattr(books,"refresh_books",old)
    assert repo.apply_fee(j["account"],fee)
    assert not repo.apply_fee(j["account"],fee)


def test_normal_native_three_minute_interval_does_not_resubscribe():
    session,calls,_=snapshot_session()
    session.resident_account=True
    session.connect()
    session.account_stream_valid=True
    session.account_checked=time.monotonic()-181
    session.refresh_account()
    assert calls==["connect"]


@pytest.mark.skipif(__import__("sys").platform != "linux", reason="production fork and Unix datagrams")
@pytest.mark.parametrize("version",[1,2])
def test_three_process_committed_delivery_and_executor_wake(tmp_path,version):
    import multiprocessing
    from doxagent.execution_wake import Wake, notify
    from doxagent.persistent_runtime_v2.journal import RuntimeJournal
    from doxagent.persistent_runtime_v2.trade_output import TradeOutputService
    from doxagent.trade_execution.repository import ExecutionRepository
    from doxagent.trade_execution.intake import ExecutionIntake
    from doxagent.trade_execution.executor import Executor
    from tests.test_trade_execution_shared_equity import PortfolioBroker
    from tests.test_trade_execution import Clock
    clock,repo,rev,_,_=setup_shared(tmp_path)
    intent=dict(intent_id="trade:IPC",ticker="MU",status="READY",
        released_at=clock().isoformat(),execution_version=version,
        expires_at=(clock()+timedelta(hours=1)).isoformat(),trade=dict(decision="LONG"),
        execution_pin=dict(revision=rev,profile=repo.profile_payload(rev)))
    path=str(repo.journal.path)
    ctx=multiprocessing.get_context("fork")
    results=ctx.Queue()
    def worker(lane):
        journal=RuntimeJournal(path,initialize=False,clock=Clock())
        async def run():
            wake=Wake()
            await wake.bind(journal,lane)
            results.put(("ready",lane))
            try:
                await wake.wait(3)
                if lane=="delivery":
                    assert await TradeOutputService(journal).deliver(ExecutionIntake(journal))==1
                    results.put(("delivered",))
                else:
                    def factory(p,**kw):
                        broker=PortfolioBroker(p,**kw)
                        broker.clock=journal.clock
                        if version==2:
                            broker.what_if=lambda *a,**k:dict(status="VALIDATED",rows=[
                                dict(initial_margin_change="500",maintenance_margin_change="400",
                                     equity_with_loan_change="-2")])
                        send=broker.submit
                        def submit(attempt):
                            assert attempt.get("execution_version",1)==version
                            results.put(("sent",time.monotonic_ns(),attempt["quantity"]))
                            return send(attempt)
                        broker.submit=submit
                        return broker
                    ex=Executor(ExecutionRepository(journal,initialize=False),broker_factory=factory)
                    await ex.step("trade:IPC:entry")
            finally:
                wake.close()
        try:asyncio.run(run())
        except BaseException as exc:
            results.put(("error",repr(exc)))
            raise
    def release():
        journal=RuntimeJournal(path,initialize=False,clock=Clock())
        started=time.monotonic_ns()
        journal.set("trade_intents",intent["intent_id"],intent)
        notify(journal,"delivery")
        results.put(("released",started))
    children=[ctx.Process(target=worker,args=(lane,)) for lane in ("delivery","executor")]
    try:
        for child in children:child.start()
        assert {results.get(timeout=5)[1] for _ in range(2)}=={"delivery","executor"}
        writer=ctx.Process(target=release);children.append(writer);writer.start()
        messages=[results.get(timeout=8) for _ in range(3)]
        assert {m[0] for m in messages}=={"released","delivered","sent"}
        for child in children:
            child.join(5)
            assert child.exitcode==0
        assert repo.require("executions","trade:IPC")["intent"]["intent_id"]=="trade:IPC"
        sent=next(m for m in messages if m[0]=="sent")
        assert sent[2]>0
    finally:
        for child in children:
            if child.is_alive():child.terminate();child.join(3)


def test_preparation_does_not_race_other_accounts_submit_reconciliation(tmp_path):
    clock,repo,e,b,j,admit,calls=entry(tmp_path)
    async def run():
        await e.entry_snapshot(b,j)
        clock.advance(2)
        other=admit("BE")
        e.entry_risks[j["account"]]=1
        b.positions[1]=1
        await e.entry_snapshot(b,other)
        assert len(calls)==1
        await e._sync(b,j["account"],force=True)
        await e.entry_snapshot(b,other,final=True)
        assert len(calls)==2
    asyncio.run(run())
