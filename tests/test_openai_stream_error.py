import json

import httpx
import pytest

from doxagent.persistent_runtime_v2.openai_platform import OpenAIPlatformClient
from doxagent.persistent_runtime_v2.transport import RuntimeResponsesError
from tests.test_openai_luna_rounds import req


@pytest.mark.parametrize('nested', [False, True])
def test_stream_error_preserves_provider_detail_in_existing_error_field(nested):
    detail = dict(code='server_error', message='upstream diagnostic '+('x'*700))
    event = dict(type='error', error=detail) if nested else dict(type='error', **detail)
    events = [dict(type='response.created', response=dict(id='resp-existing',status='in_progress')), event]
    body = ''.join('data: '+json.dumps(e)+'\n\n' for e in events)
    client = OpenAIPlatformClient('offline',client=httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200,headers={'x-request-id':'existing-request'},content=body))))
    try:
        with pytest.raises(RuntimeResponsesError) as found:
            client.complete(req())
        error = found.value
        assert error.code == 'provider_stream_failed' and error.retryable
        assert 'code=server_error' in str(error) and 'upstream diagnostic' in str(error)
        assert len(str(error)) < 600
        assert error.usage['response_id']=='resp-existing'
        assert error.usage['provider_usage']['request_id']=='existing-request'
    finally:
        client.close()
