from doxagent.site_strategy.schema import FailureCategory
from doxagent.site_strategy.runtime import RuntimeResponse
from tests.test_reuters_dual_active import setup


async def test_observed_403_is_not_reported_as_missing_proxy_resource(setup,monkeypatch):
    repo,service,store,scope,request,resolved,attempts=setup
    async def denied(request,resolved,combination,profile,egress):
        return RuntimeResponse(403,request.url,{},body='Observed denial'),FailureCategory.AUTH_OR_ACCESS_UNKNOWN,'http_403',1
    monkeypatch.setattr(service,'_attempt',denied)
    result=await service._execute_uncached(request)
    assert result.status_code==403 and result.failure_category==FailureCategory.AUTH_OR_ACCESS_UNKNOWN
    assert result.reason_code=='http_403' and result.disposition.value=='ACCESS_EXHAUSTED'
