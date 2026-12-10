import json

import httpx
import pytest

from doxagent.persistent_runtime_v2.openai_platform import OpenAIPlatformClient
from doxagent.persistent_runtime_v2.transport import RuntimeResponsesError
from tests.test_openai_luna_rounds import req


@pytest.mark.parametrize('nested', [False, True])
@pytest.mark.parametrize('code', ['server_error','credit_balance_exhausted','insufficient_quota'])
def test_stream_error_preserves_provider_detail_in_existing_error_field(nested, code):
    detail = dict(code=code, message='upstream diagnostic '+('x'*700))
    event = dict(type='error', error=detail) if nested else dict(type='error', **detail)
    events = [dict(type='response.created', response=dict(id='resp-existing',status='in_progress')), event]
    body = ''.join('data: '+json.dumps(e)+'\n\n' for e in events)
    client = OpenAIPlatformClient('offline',client=httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200,headers={'x-request-id':'existing-request'},content=body))))
    try:
        with pytest.raises(RuntimeResponsesError) as found:
            client.complete(req())
        error = found.value
        assert error.code == ('provider_stream_failed' if code=='server_error' else 'provider_balance_unavailable')
        assert error.retryable is (code=='server_error')
        assert 'code='+code in str(error) and 'upstream diagnostic' in str(error)
        assert len(str(error)) < 600
        assert error.usage['response_id']=='resp-existing'
        assert error.usage['provider_usage']['request_id']=='existing-request'
    finally:
        client.close()


@pytest.mark.parametrize('status', [402,429])
def test_http_credit_error_uses_the_same_existing_balance_disposition(status):
    client = OpenAIPlatformClient('offline',client=httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(status,json={'error':{'code':'credit_balance_exhausted'}}))))
    try:
        with pytest.raises(RuntimeResponsesError) as found:
            client.complete(req())
        assert found.value.code=='provider_balance_unavailable' and not found.value.retryable
    finally:
        client.close()
