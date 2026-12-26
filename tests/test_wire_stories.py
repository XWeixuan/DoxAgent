"""Real Bus preparation/commit, native evidence and at-least-once capture boundaries."""
import itertools
from types import SimpleNamespace

import pytest

from doxagent.content_enrichment.native import native_article
from doxagent.message_bus_v2.ibkr_identity import normalize_message
from doxagent.message_bus_v2.schema import utc_now
from doxagent.message_bus_v2.wire_stories import WireBatch, assembled_content
from doxagent.message_bus_v2.wire_stories import publisher_url
from tests.test_ibkr_channel_dedup import sdk_message, pipeline
from tests.test_cross_source_live_dedup import capture, drain, publications
from tests.test_message_bus_v2_deduplication import BODY

TITLE = 'Press Release: Micron Technology Announces New Clinical Results'
PREFIX = 'Press Release: Micron Technology Announces'


@pytest.fixture(autouse=True)
def fixed_provider_clock(monkeypatch):
    # Publication time belongs to the provider. It must not advance as this
    # test simulates delayed/duplicate channel deliveries across wall seconds.
    from tests.test_ibkr_channel_dedup import sdk_message as create
    stamp=utc_now().replace(microsecond=0)
    def fixed(*args,**kwargs):
        msg=create(*args,**kwargs)
        return msg.model_copy(update={'published_at':stamp,'raw_payload':{
            **msg.raw_payload,'time':stamp.strftime('%Y-%m-%d %H:%M:%S')}})
    monkeypatch.setattr(__name__+'.sdk_message',fixed)


def part(n, *, total=3, channel='DJ-N', core=None, body=None):
    msg = sdk_message(channel, core=core or str(1000+n),
        title=TITLE if n == 1 else PREFIX + f' -{n}-', body=body or (BODY + f' Part number {n}.'))
    p = dict(msg.raw_payload)
    if n < total:
        p['articleText'] = p['articleText'].replace('(END)', '(MORE TO FOLLOW)')
    return normalize_message(msg.model_copy(update={'raw_payload': p}))


def prepare(pipeline, messages):
    repo, bus, _ = pipeline
    from doxagent.message_bus_v2.schema import UpdateActor
    source = bus.require_source('ibkr_news')
    binding = repo.get_binding('MU:ibkr_news') or bus.configure_binding(
        ticker='MU', source_id='ibkr_news', source_parameters={}, actor=UpdateActor.SYSTEM)
    live = bus.live_queue.repository
    return live.prepare_input(source, [(binding.binding_id, 'MU', 0)], messages,
        observed_at=utc_now().isoformat(), unit='HEAD')


@pytest.mark.parametrize('order', list(itertools.permutations([1,2,3])))
def test_online_order_joins_only_after_last_required_part(pipeline, order):
    live = pipeline[1].live_queue.repository
    outputs=[]
    for n in order:
        batch=prepare(pipeline,[part(n)])
        outputs.extend(batch)
        live.accept(batch,capture_id='capture'+str(n))
        assert bool(batch) == (n == order[-1])
    assert len(outputs)==1
    msg=live.load(outputs[0]['ref'])
    assert len(msg['raw_payload']['wire_parts'])==3
    assert msg['body']==assembled_content(msg['raw_payload'])
    assert native_article(__import__('doxagent.message_bus_v2.schema',fromlist=['RawMessageInput']).RawMessageInput.model_validate(msg))


def test_pending_input_and_capture_ack_are_atomic_and_restart_safe(pipeline):
    live=pipeline[1].live_queue.repository
    a=prepare(pipeline,[part(1)]);b=prepare(pipeline,[part(2)])
    live.accept(a,capture_id='a')
    with pytest.raises(RuntimeError,match='snapshot_changed'):live.accept(b,capture_id='b')
    with pipeline[0]._connect() as db:
        assert db.execute("SELECT count(*) FROM collection_acceptances WHERE capture_id='b'").fetchone()[0]==0
        assert db.execute('SELECT count(*) FROM wire_story_inputs').fetchone()[0]==1
    # A new owner reuses durable members, never a process-local assembly cache.
    from doxagent.message_bus_v2.live_repository import LiveRepository
    pipeline[1].live_queue.repository=LiveRepository(pipeline[0])
    batch=prepare(pipeline,[part(2),part(3)])
    assert len(batch)==1
    pipeline[1].live_queue.repository.accept(batch,capture_id='b')
    assert pipeline[1].live_queue.repository.accept(batch,capture_id='b')==[]


@pytest.mark.parametrize('missing',[1,2,3])
def test_missing_never_publishes_partial_as_full(pipeline,missing):
    batch=prepare(pipeline,[part(n) for n in range(1,4) if n!=missing])
    assert not batch
    pipeline[1].live_queue.repository.accept(batch)
    assert not publications(pipeline)


def test_explicit_fragment_cannot_bypass_native_completeness(pipeline):
    assert native_article(part(1)) is None
    assert native_article(part(3)) is None
    assert native_article(sdk_message(body=None)) is not None


def test_unknown_format_and_unrelated_flash_have_no_assembly_wait(pipeline):
    a=sdk_message(core='abc',body=None,title='Micron Revenue Increases By 10 Percent')
    b=sdk_message(core='def',body=None,title='Micron Profits Decline By 5 Percent')
    batch=prepare(pipeline,[a,b])
    assert len(batch)==2


async def test_channels_and_distinct_ids_publish_once_after_assembly(pipeline):
    for n in [2,1,3]:capture(pipeline,'ibkr_news',part(n))
    await drain(pipeline)
    assert len(publications(pipeline))==1
    # Both same-suffix and different-suffix content-equivalent deliveries.
    for channel,offset in [('DJ-GM',0),('DJ-RTA',3000)]:
        for n in [1,2,3]:capture(pipeline,'ibkr_news',part(n,channel=channel,core=str(1000+n+offset)))
        await drain(pipeline)
        assert len(publications(pipeline))==1
    raw=pipeline[0].get_raw(publications(pipeline)[0][0])
    assert 'Part number 1.' in raw.body and 'Part number 3.' in raw.body
    assert raw.metadata['media_enrichment']['extraction_method']=='native_provider_assembly'


def test_same_number_different_native_content_is_not_silently_selected(pipeline):
    batch=prepare(pipeline,[part(1),part(2),part(2,core='f00d',body=BODY+' Different safety facts.'),part(3)])
    assert not batch


def test_two_live_roots_with_shared_prefix_do_not_mix(pipeline):
    first=part(1);other=part(1,core='ff001',body=BODY+' Independent study.')
    other=other.model_copy(update={'raw_payload':{**other.raw_payload,'headline':'{A:800015:L:en}'+TITLE+' In Another Study'}})
    assert not prepare(pipeline,[first,other,part(2),part(3)])


def test_proof_rejects_dropped_or_reordered_members(pipeline):
    batch=prepare(pipeline,[part(1),part(2),part(3)])
    msg=pipeline[1].live_queue.repository.load(batch[0]['ref']);p=msg['raw_payload']
    assert assembled_content({**p,'wire_parts':list(reversed(p['wire_parts']))}) is None
    assert assembled_content({**p,'wire_parts':[p['wire_parts'][0],p['wire_parts'][2]]}) is None


def test_clinical_comparisons_survive_markup_cleaning():
    msg = sdk_message(body='Response p <0.05 and dose >50 mg. <b>Safety</b> improved.')
    assert msg.body == 'Response p <0.05 and dose >50 mg. Safety improved.'


def test_scope_and_language_do_not_join(pipeline):
    tail = part(3)
    for metadata in [{'body_access_scope': 'private:another'}]:
        different = tail.model_copy(update={'metadata': {**tail.metadata, **metadata}})
        assert not prepare(pipeline, [part(1), part(2), different])
    different = tail.model_copy(update={'raw_payload': {**tail.raw_payload,
        'headline': tail.raw_payload['headline'].replace('L:en', 'L:fr')}})
    assert not prepare(pipeline, [part(1), part(2), different])


async def test_same_native_id_cannot_merge_different_entitlements(pipeline):
    for scope in ['private:first','private:second']:
        msg=sdk_message()
        msg=msg.model_copy(update={'metadata':{**msg.metadata,'body_access_scope':scope}})
        capture(pipeline,'ibkr_news',msg)
        await drain(pipeline)
    assert len(publications(pipeline))==2


def test_latest_physical_revision_wins_over_late_cached_channel(pipeline):
    from doxagent.message_bus_v2.schema import RawMessageInput
    live=pipeline[1].live_queue.repository
    def version(body, at, channel):
        msg=part(2,body=body,channel=channel)
        return msg.model_copy(update={'raw_payload':{**msg.raw_payload,'sdk_body':{'result_at':at}}})
    original=version(BODY+' ICANS occurred in 5 patients.','2026-12-23T01:00:00+00:00','DJ-N')
    updated=version(BODY+' ICANS occurred in 6 patients.','2026-12-23T01:00:02+00:00','DJ-GM')
    for msg in [part(1),original,part(3),updated,
                version(original.body,'2026-12-23T01:00:00+00:00','DJ-RTA')]:
        batch=prepare(pipeline,[msg]);live.accept(batch)
    msg=RawMessageInput.model_validate(live.load(batch[0]['ref']))
    assert '6 patients' in msg.body and '5 patients' not in msg.body
    with pipeline[0]._connect() as db:
        for member in msg.metadata['wire_material']['members']:
            row=db.execute('SELECT payload FROM wire_story_inputs WHERE id=?',(member['input_id'],)).fetchone()
            import json
            saved=json.loads(row[0])
            assert saved['fragment']['digest']==member['digest']


def test_same_alias_conflicting_content_without_revision_order_is_held(pipeline):
    a=part(2,body=BODY+' ICANS in 5 patients.')
    b=part(2,body=BODY+' ICANS in 6 patients.')
    assert not prepare(pipeline,[part(1),a,b,part(3)])


def test_published_clock_skew_does_not_defeat_out_of_order_arrival(pipeline):
    from datetime import timedelta
    tail=part(2).model_copy(update={'published_at':part(1).published_at-timedelta(seconds=1)})
    assert prepare(pipeline,[tail,part(1),part(3)])


def test_explicit_fresh_correction_can_return_to_an_earlier_content_version(pipeline):
    live=pipeline[1].live_queue.repository
    def version(body,second,cache=False):
        msg=part(2,body=body)
        return msg.model_copy(update={'raw_payload':{**msg.raw_payload,'sdk_body':{
            'result_at':f'2026-12-23T01:00:{second:02d}+00:00','cache_reused':cache}}})
    a=BODY+' ICANS in 5 patients.';b=BODY+' ICANS in 6 patients.'
    for msg in [part(1),version(a,0),part(3),version(b,1),version(a,2)]:
        rows=prepare(pipeline,[msg]);live.accept(rows)
    assert '5 patients' in live.load(rows[0]['ref'])['body']


async def test_concurrent_capture_members_retry_cas_without_source_backoff(pipeline):
    import asyncio
    from doxagent.message_bus_v2.collection_plane.bridge import CaptureBridge
    acknowledged=[];retries=[]
    store=SimpleNamespace(acknowledge=lambda key:acknowledged.append(key),
                          retry=lambda key,error:retries.append((key,error)))
    bridge=CaptureBridge(pipeline[1],store=store)
    bridge.prepare=lambda row:prepare(pipeline,[row['message']])
    rows=[dict(capture_id=code+str(n),message=part(n,channel=code))
          for code in ['DJ-N','DJ-GM','DJ-RTA','DJ-RTE','DJ-RTG'] for n in [2,1,3]]
    await asyncio.gather(*(bridge.deliver(row) for row in rows))
    assert len(acknowledged)==15 and not retries
    await drain(pipeline)
    assert len(publications(pipeline))==1


@pytest.mark.parametrize('reason',['reference','old_date','changed_number','invalid_date'])
def test_publisher_fallback_rejects_reference_or_stale_release(reason):
    title='Micron Technology Announces New Clinical Results Dose 5 mg'
    url='https://www.globenewswire.com/news-release/2026/12/23/123/en/Micron-Technology-Announces-New-Clinical-Results-Dose-5-mg.html'
    label='Original release'
    if reason=='reference':label='Prior study'
    if reason=='old_date':url=url.replace('/2026/','/2025/')
    if reason=='invalid_date':url=url.replace('/12/','/99/')
    if reason=='changed_number':url=url.replace('Dose-5','Dose-3')
    msg=sdk_message(title=title).model_dump(mode='json')
    msg['raw_payload']['articleText']+='<a href="'+url+'">'+label+'</a>'
    assert publisher_url(msg,title) is None


def test_fallback_uses_only_a_matching_original_release(pipeline):
    from datetime import timedelta

    root=part(1)
    day = root.published_at.strftime('%Y/%m/%d')
    href=f'https://www.globenewswire.com/news-release/{day}/123/en/Micron-Technology-Announces-New-Clinical-Results.html'
    def linked(url):
        return root.model_copy(update={'raw_payload':{**root.raw_payload,
            'articleText':root.raw_payload['articleText']+'<a href="'+url+'">original release</a>'}})
    assert not prepare(pipeline,[linked('https://example.com/reference')])
    stale = (root.published_at - timedelta(days=2)).strftime('%Y/%m/%d')
    assert not prepare(pipeline, [linked(href.replace(day, stale))])
    batch=prepare(pipeline,[linked(href)])
    assert len(batch)==1 and batch[0]['body_due']
    msg=pipeline[1].live_queue.repository.load(batch[0]['ref'])
    assert msg['body'] is None and msg['url']==href
    assert msg['metadata']['wire_material']['complete'] is False
    pipeline[1].live_queue.repository.accept(batch)
    complete=prepare(pipeline,[part(2),part(3)])
    assert len(complete)==1 and 'body_due' not in complete[0]
