from datetime import timedelta

import pytest

from doxagent.message_bus_v2.schema import PollResult,utc_now,AcquisitionFailure
from tests.test_message_collection_plane import setup_plane


@pytest.mark.parametrize('reason,expected',[('identity_control_busy','deferred'),('HTTP_RATE_LIMIT','failed')])
async def test_control_deferral_does_not_count_as_provider_failure(tmp_path,reason,expected):
    repo,_,worker,adapter,store=setup_plane(tmp_path)
    await worker.refresh(seeds=True)
    args=next(iter(worker.desired.values()))
    async def poll(context):
        if reason=='identity_control_busy':
            return PollResult(window_done=False,site_access_deferred=True,
                site_access_deferred_reason=reason,site_access_retry_not_before=utc_now()+timedelta(seconds=60))
        return PollResult(failures=[AcquisitionFailure(source_id=context.source.source_id,
            binding_id=context.binding.binding_id,ticker=context.ticker,error_code=reason,
            error_message='real provider429',raw_hash='test',original_payload={})])
    adapter.poll=poll
    try:
        await worker.acquire(*args);store.flush()
        state=store.states()[(args[1][0].binding_id,args[2])]['state']
        assert state['status']==expected
        assert not state.get('last_success_at')
        with store.connect()as db:
            row=db.execute('select sum(requests),sum(failures),sum(deferred) from collector_hour').fetchone()
        assert tuple(row)==((0,0,1)if expected=='deferred'else(0,1,0))
    finally:
        store.close();repo.close()
