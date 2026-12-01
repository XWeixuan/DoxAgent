import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from doxagent.message_bus_v2.biopharma_sources import initial_sources, listing_recipes
from doxagent.message_bus_v2.public_listing import ListingAdapter
from doxagent.message_bus_v2.technology_sources import Capture
from tests.test_biopharma_sources import NOW, FIXTURES


@pytest.mark.asyncio
async def test_child_admission_wait_does_not_expire_parent_network_timer(monkeypatch):
    monkeypatch.setattr('doxagent.message_bus_v2.public_listing.PRIMARY_TIMEOUT_SECONDS', .01)
    source=next(s for s in initial_sources() if s.source_id=='fiercebiotech_biotech')
    recipe=listing_recipes()[source.source_id][0]
    row=json.loads((FIXTURES/'fierce.json').read_text())['data'][0]
    adapter=ListingAdapter(SimpleNamespace(),SimpleNamespace())
    adapter._fierce_public_header=(NOW,'public-header')
    async def fetch(url, spec, **kwargs):
        if '/fronts/' in url:
            value={'articles':[{'uuid':row['id'],'nid':row['attributes']['drupal_internal__nid']}],'pager':{'count':1}}
        else:
            await asyncio.sleep(.03)  # the child's own transport/admission budget
            value={'data':row}
        return Capture(200,url,json.dumps(value),{})
    adapter._fetch=fetch
    @asynccontextmanager
    async def permit():yield
    context=SimpleNamespace(source=source,checkpoint={},requested_at=NOW,request_permit=permit,ticker='XENE')
    result=await adapter._one(context,recipe,shared=False)
    assert not result.failures
    assert len(result.messages)==1
