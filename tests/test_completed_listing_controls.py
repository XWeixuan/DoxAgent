from types import SimpleNamespace

from doxagent.message_bus_v2.defense_sources import initial_sources
from doxagent.message_bus_v2.scheduler import GlobalPollScheduler
from doxagent.message_bus_v2.schema import PollState, TickerSourceBinding, utc_now
from doxagent.message_bus_v2.collection_plane.worker import Collector
from doxagent.site_strategy.verification import validate_crawler_capture
from tests.test_barrons_native_news_capture import feeds
from doxagent.message_bus_v2.barrons_sources import render_news_feeds


def test_barrons_verified_zero_channel_survives_governance_validation():
    response=SimpleNamespace(body=render_news_feeds([feeds()[1]],channels=['BarronsDowJonesNetwork']),
        recovery_id=None,assessment=None,recipe_result=None)
    request=SimpleNamespace(recipe_ref='builtin:barrons_ticker@1',recipe_parameters={'ticker':'SECZ'})
    assert validate_crawler_capture('barrons_ticker_news',response,request)


def test_completed_calcalist_tail_is_retained_but_new_head_gets_fresh_cursor():
    source=next(s for s in initial_sources() if s.source_id=='calcalist_search')
    binding=TickerSourceBinding(binding_id='ONDS:calcalist_search',ticker='ONDS',source_id=source.source_id)
    head={'endpoints':{'term':{'tail_pending':True,'head_revision':'first','page':10}}}
    tail={'endpoints':{'term':{'tail_pending':False,'head_revision':'first','page':80}}}
    collector=object.__new__(Collector)
    collector.config=SimpleNamespace(seeds={})
    collector.states={(binding.binding_id,'QUERY:q'):{'required':1,'state':{'checkpoint':head}},
                      (binding.binding_id,'TAIL:q'):{'required':-1,'state':{'checkpoint':tail}}}
    state=collector.binding_state(binding)
    assert 'TAIL:q' in state.units  # Completion evidence survives retirement/restart planning.
    planner=object.__new__(GlobalPollScheduler)
    planner._query_plans={(source.source_id,binding.ticker):{'queries':[{'query_key':'q','query':'term'}]}}
    def work(value):return [o for _,o in planner.work_units(source,binding,value,utc_now(),include_all=True)]
    assert [o['acquisition_unit'] for o in work(state)]==['QUERY:q']
    head['endpoints']['term']['head_revision']='second'
    state=collector.binding_state(binding)
    pending=next(o for o in work(state) if o['acquisition_unit']=='TAIL:q')
    assert pending['checkpoint']['endpoints']['term']['page']==10
    assert pending['query_plan_override']['_coverage_head_revision']=={'term':'second'}
    # Completing the second head must not reactivate the first failure on refresh.
    tail['endpoints']['term']['head_revision']='second'
    assert [o['acquisition_unit'] for o in work(collector.binding_state(binding))]==['QUERY:q']
