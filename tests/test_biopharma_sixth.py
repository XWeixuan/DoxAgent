import json
from datetime import datetime,timezone
from types import SimpleNamespace
from html import escape
import pytest

from doxagent.message_bus_v2.biopharma_sixth import *
from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing as parse_ir
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.biopharma_sources import initial_sources,SOURCES,listing_recipes
from doxagent.message_bus_v2.public_listing import endpoint_units
from scripts.ops.configure_biopharma_sixth_sources import configure


def spec(eid):return next(s for s in initial_endpoints() if s.endpoint_id==eid)

def test_pharming_press_release_type_includes_corporate_news_and_excludes_other_types():
    data=[{'_id':'a','title':'Corporate financing','date':'2026-12-30','slug':'a','mediaTypeRef':{'value':'pressRelease'},'tags':['Corporate News']},
          {'_id':'b','title':'Medical update','date':'2026-12-29','slug':'b','mediaTypeRef':{'value':'pressRelease'},'tags':['Products']},
          {'_id':'c','title':'Media interview','date':'2026-12-31','slug':'c','mediaTypeRef':{'value':'media'}}]
    payload=json.dumps('0:'+json.dumps({'news':data})+'\n')
    raw='<script>self.__next_f.push([1,'+payload+'])</script>'
    rows,_=parse_ir(spec('phar.press'),raw)
    assert [m.title for m in rows]==['Corporate financing','Medical update']
    assert all(m.publication_time_basis=='DATE' for m in rows)
    assert all(m.published_at.hour==23 for m in rows) # Europe/Amsterdam midnight, UTC prior day.


def test_pepgen_display_date_wins_over_broken_machine_attribute():
    raw='<article class="node--type-nir-news"><time datetime="2023-06-09">11 Nov 26</time><div class="nir-widget--news--headline"><a href="/news-releases/news-release-details/offering">PepGen Offering</a></div></article>'
    rows,_=parse_ir(spec('pepg.press'),raw)
    assert rows[0].published_at==datetime(2026,11,11,5,tzinfo=timezone.utc)
    assert rows[0].publication_time_basis=='DATE'


def test_tango_event_time_is_not_future_publication_and_new_document_changes_revision():
    raw='<article><div><a href="/events/event-details/test">Conference</a></div><time>Jan 11 2027</time>{}</article>'
    a,_=parse_ir(spec('tngx.events'),raw.format(''))
    b,_=parse_ir(spec('tngx.events'),raw.format('<a href="/static-files/presentation">Presentation</a>'))
    assert a[0].publication_time_basis=='UNKNOWN_FIRST_SEEN'
    assert a[0].metadata['publication_time_precision']=='unknown'
    assert abs((datetime.now(timezone.utc)-a[0].published_at).total_seconds())<5
    assert a[0].raw_payload['content_hash']!=b[0].raw_payload['content_hash']
    assert a[0].url==b[0].url


def test_drts_excludes_blog_and_tracks_real_publication_and_revision():
    row={'id':4,'link':'https://alphatau.com/press/','title':{'rendered':'Alpha Tau Results'},'date_gmt':'2026-12-30T13:00:00','modified_gmt':'2026-12-30T14:00:00','categories':[24]}
    a,_=parse_ir(spec('drts.press'),json.dumps([row]))
    assert a[0].published_at.hour==13 and a[0].raw_payload['guid']=='4'
    with pytest.raises(ValueError,match='category_not_applied'):parse_ir(spec('drts.press'),json.dumps([{**row,'categories':[1]}]))


def test_recalls_only_gets_members_phar_autl_without_changing_existing_fda_units():
    s=next(s for s in initial_sources() if s.source_id=='fda_release')
    for ticker in ['PHAR','AUTL','ORKA','BHVN','NTRA']:
        units=endpoint_units(s,SimpleNamespace(ticker=ticker,source_parameters={}))
        assert any(r.parser=='bio_fda_recalls' for r in units.values())==(ticker in {'PHAR','AUTL'})
        assert len(units)==(10 if ticker in {'PHAR','AUTL'} else 9)


def test_euronext_company_scope_and_timezone():
    raw='<table><tr><td class="field-company-name">PHARMING GROUP</td><td class="pub-datetime"><span>23 Dec 2026</span><span>17:45 CET</span></td><td><a data-node-nid="123">Pharming Supply Update</a></td></tr></table>'
    rows=euronext_rows(raw)
    assert rows[0][2]=='2026-12-23T17:45:00+01:00'
    with pytest.raises(ValueError,match='scope_changed'):euronext_rows(raw.replace('PHARMING GROUP','OTHER COMPANY'))


def test_configuration_prepares_all_ten_and_does_not_create_monitor_states_or_terms(tmp_path):
    from tests.fixtures.message_bus_v2 import _bus
    repo,bus=_bus(tmp_path/'bus.sqlite3')
    try:
        states=repo.list_ticker_states();out=configure(bus)
        for ticker in TICKERS:
            ids=set(out[ticker]['bound_sources'])
            assert not ids&{'reuters_site_search','investing_ticker_news','investorshub_ticker_news','barrons_ticker_news'}
            assert ('euronext_pharming' in ids)==(ticker=='PHAR')
            assert ('ema_chmp_highlights' in ids)==(ticker in {'PHAR','AUTL'})
            assert ('cms_medicare_coverage' in ids)==(ticker=='AUTL')
            assert not repo.get_binding(ticker+':fda_release').enabled
            assert repo.get_binding(ticker+':corporate_ir_press_releases').enabled
            assert len(out[ticker]['ir_endpoints'])==(2 if ticker=='TNGX' else 1)
        versions={b.binding_id:b.version for b in repo.list_bindings()};configure(bus)
        assert versions=={b.binding_id:b.version for b in repo.list_bindings()}
        assert repo.list_ticker_states()==states
    finally:repo.close()


@pytest.mark.asyncio
async def test_pharming_english_pdf_is_complete_and_dutch_is_not_fetched(monkeypatch):
    import doxagent.message_bus_v2.fintech_body as fb
    title='Pharming quarterly results'
    pdf=title+'\n'+('Economic terms and clinical data. '*150)+'\nFOOTNOTE LAST ROW AND CONTACTS'
    monkeypatch.setattr(fb,'pdf_text',lambda b:pdf)
    calls=[]
    raw='<html><body><main><h1>'+title+'</h1><div class="[&>p]:mb-5"><p>Summary</p></div><a href="https://cdn.sanity.io/files/7cfy8hie/production/en.pdf">Download English</a><a href="https://cdn.sanity.io/files/7cfy8hie/production/nl.pdf">Nederlands</a></main></body></html>'
    async def fetch(s,**kwargs):
        calls.append(kwargs.get('url'))
        return SimpleNamespace(status=200,body=raw,url=kwargs['url'],raw_bytes=b'%PDF-fake',request_started_at=None)
    import asyncio
    reader=SimpleNamespace(http=SimpleNamespace(fetch=fetch),slots=asyncio.Semaphore(1));record=SimpleNamespace(url='https://www.pharming.com/our-news/test',title=title)
    result=await scoped_body(reader,spec('phar.press'),SimpleNamespace(message=SimpleNamespace(title=title)),record)
    assert result.diagnostics['outcome']=='FULL' and result.content.endswith('FOOTNOTE LAST ROW AND CONTACTS')
    assert len(calls)==2 and not any('nl.pdf' in x for x in calls)


def test_supplied_fast_rules_preserve_existing_full_massive_and_enable_terms_consumers(tmp_path):
    from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService, TickerMonitoringTerms
    from scripts.ops.apply_biopharma_sixth_terms import configure as apply
    from tests.fixtures.message_bus_v2 import _bus
    repo,bus=_bus(tmp_path/'bus.sqlite3')
    rule=lambda s:{'en':{'groups':[{'id':'company','any':[{'literal':s}]}]}}
    make=lambda t:TickerMonitoringTerms.model_validate({'ticker':t,'expected_revision':0,'l1_concepts':[{'concept_id':'company','expressions':{'en':t}}],'l2':rule(t),'massive_fastlane':rule(t+' New Fast'),'definition':{'relevant':'New definition','irrelevant':'Other companies'},'x_accounts':[]})
    try:
        configure(bus);service=MonitoringTermsService(repo)
        old=make('ORKA').model_copy(update={'massive_l2':{'en':make('ORKA').l2['en']}})
        service.apply(old,actor='test');prior=service.get('ORKA')[1].massive_l2
        inputs={t:(make(t),'digest') for t in TICKERS}
        states=repo.list_ticker_states();out=apply(repo,inputs,tmp_path/'before.json',apply=True)
        assert all(repo.get_binding(t+':fda_release').enabled for t in TICKERS)
        for t in TICKERS:
            saved=service.get(t)[1]
            assert saved.l2==inputs[t][0].l2 and saved.massive_fastlane==inputs[t][0].massive_fastlane
            assert saved.x_accounts==[]
            assert saved.massive_l2==(prior if t=='ORKA' else saved.massive_fastlane)
        assert out['ORKA']['massive_full_preserved']
        assert repo.list_ticker_states()==states
        again=apply(repo,inputs,tmp_path/'again.json',apply=True)
        assert all(not r['terms_changed'] and not r['switch_changes'] for r in again.values())
    finally:repo.close()
