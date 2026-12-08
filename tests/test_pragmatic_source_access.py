from datetime import UTC, datetime
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest
from doxagent.message_bus_v2.hims_sources import SOURCES,body_spec
from doxagent.message_bus_v2.public_listing import RECIPES,parse_listing
NOW=datetime(2026,12,8,tzinfo=UTC)
SID='hims_related_press_releases'

def test_related_companies_routes_and_lilly_official_rss():
    spec=SOURCES[SID];recipes=RECIPES[SID]
    assert recipes[0].url=='https://www.novonordisk-us.com/media/press-releases.html'
    assert recipes[0].route=='direct'
    assert [r.route for r in recipes[1:]]==['tr-standard-1','de-standard-1']
    raw='<rss version="2.0"><channel><item><title>Lilly clinical results</title><link>https://investor.lilly.com/news-releases/news-release-details/clinical-results</link><pubDate>Mon, 07 Dec 2026 07:00:00 -0500</pubDate></item></channel></rss>'
    m=parse_listing(recipes[1],spec,raw,NOW)[0]
    assert m.publication_time_basis=='EXACT' and m.published_at.hour==12
    assert body_spec(spec,m.url).route=='tr-standard-1'
    assert body_spec(spec,'https://www.novonordisk-us.com/media/press-releases/result.html').route=='direct'

def test_ro_company_scope_and_native_wire_minute_precision():
    raw='''<html><h1>News from Ro <span>Company news</span></h1><a class="newsreleaseconsolidatelink" href="/news-releases/ro-announcement-123.html"><h3><small>Dec 07, 2026, 09:00 ET</small>Ro announcement</h3><p>Company release summary</p></a></html>'''
    spec=SOURCES[SID];recipe=RECIPES[SID][2]
    m=parse_listing(recipe,spec,raw,NOW)[0]
    assert m.title=='Ro announcement' and m.source=='Ro'
    assert m.metadata['publication_time_precision']=='minute'
    assert m.published_at.hour==14 and body_spec(spec,m.url).route=='de-standard-1'
    with pytest.raises(ValueError,match='company_scope_changed'):
        parse_listing(recipe,spec,raw.replace('News from Ro ','News from Roche '),NOW)
    with pytest.raises(ValueError,match='company_scope_changed'):
        parse_listing(recipe,spec,'<html><title>Client Challenge</title></html>',NOW)

@pytest.mark.asyncio
@pytest.mark.parametrize('url,route',[
 ('https://investor.lilly.com/news-releases/news-release-details/example','tr-standard-1'),
 ('https://www.prnewswire.com/news-releases/ro-example.html','de-standard-1')])
async def test_body_uses_same_verified_host_route_without_browser_or_fallback(url,route):
    from doxagent.message_bus_v2.technology_body import TechnologyBodyReader
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
    http=SimpleNamespace(fetch=AsyncMock(return_value=SimpleNamespace(status=403,headers={},url=url)))
    job=SimpleNamespace(source=SimpleNamespace(source_id=SID,adapter_ref='builtin:technology_public@1'),message=SimpleNamespace(title='Release',raw_payload={}))
    record=MediaEnrichmentRecord('test','test',SID,'HIMS','Release',None,url)
    result=await TechnologyBodyReader(http=http).extract(job,record)
    assert result.http_status==403 and not result.content
    assert http.fetch.await_count==1
    assert http.fetch.call_args.args[1].route==route and http.fetch.call_args.args[1].transport=='curl'


def test_removed_entrances_cannot_be_resubscribed_by_defaults():
    from doxagent.message_bus_v2.manifests import initial_sources
    from doxagent.message_bus_v2.space_sources import subscription_ids,RKLB_ADDITIONS
    from doxagent.message_bus_v2.fly_sources import SOURCES as FLY
    retired={"eu_council_space","telecoms_satellite","via_satellite"}
    definitions=initial_sources()
    assert not retired & {s.source_id for s in definitions}
    assert not retired & subscription_ids(definitions,"ASTS")
    assert not retired & RKLB_ADDITIONS
    assert len(RECIPES['fly_commercial_newsrooms'])==2
    assert [r.parser for r in RECIPES['fly_commercial_newsrooms']]==['fly_northrop','fly_lockheed']
    assert [r.method for r in RECIPES['fly_commercial_newsrooms']]==['GET','POST']
    assert [r.route for r in RECIPES['fly_commercial_newsrooms']]==['direct','us-standard-5']
    assert not any('synspective' in u for u in FLY['fly_commercial_newsrooms'].urls)

def test_source_control_change_preserves_healthy_bindings_and_history(tmp_path):
    import importlib.util
    from pathlib import Path
    from doxagent.message_bus_v2.repository import MessageBusV2Repository
    from doxagent.message_bus_v2.service import MessageBusV2Service
    from doxagent.message_bus_v2.schema import SourceDefinition,UpdateActor
    from doxagent.message_bus_v2.fly_sources import initial_sources as fly
    from doxagent.message_bus_v2.hims_sources import initial_sources as hims
    file=Path(__file__).parents[1]/'scripts/ops/source_pragmatic_controls_20261208.py'
    loader=importlib.util.spec_from_file_location('pragmatic_controls',file);mod=importlib.util.module_from_spec(loader);loader.loader.exec_module(mod)
    repo=MessageBusV2Repository(tmp_path/'bus.db');service=MessageBusV2Service(repo)
    try:
        for source in [*fly(),*hims()]:
            if source.source_id in mod.ACTIVE:service.register_source(source)
        for sid in mod.FROZEN:
            # Simulate the pre-retirement registry, retained as history.
            source=SourceDefinition(source_id=sid,display_name=sid,kind='crawler',adapter_ref='builtin:technology_public@1',scheduler_group='test')
            repo.save_source(source)
            service.configure_binding(ticker='ASTS',source_id=sid,actor=UpdateActor.SYSTEM)
        for sid,ticker in [('hims_related_press_releases','HIMS'),('fly_commercial_newsrooms','FLY')]:
            service.configure_binding(ticker=ticker,source_id=sid,actor=UpdateActor.SYSTEM)
        keep={'binding_id','ticker','source_id','source_parameters','polling','streaming','enabled'}
        before=[b.model_dump(include=keep) for b in repo.list_bindings() if b.source_id in mod.ACTIVE]
        result=mod.apply(repo,service,tmp_path/'private-before.json')
        assert len(result['unbound'])==3
        assert before==[b.model_dump(include=keep) for b in repo.list_bindings() if b.source_id in mod.ACTIVE]
        for sid in mod.FROZEN:
            assert not repo.get_source(sid).enabled and not repo.list_bindings(source_id=sid)
            assert repo.source_revision(sid,1) is not None
        assert mod.apply(repo,service,tmp_path/'unused.json')['already_applied']
    finally:repo.close()
