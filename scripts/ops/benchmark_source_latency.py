"""Isolated 40-target BODY -> real dispatch -> Stream; fake network, temp DB only."""
import argparse,asyncio,json,math,tempfile,time
from pathlib import Path
from datetime import datetime,UTC
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.live import LiveQueue,LiveDeliveryWorker
from doxagent.message_bus_v2.schema import RawMessageInput,utc_now,UpdateActor
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService,TickerMonitoringTerms
from doxagent.content_enrichment.service import ContentEnrichmentHub
from doxagent.monitoring.media_enrichment import MediaExtractionResult,FetchAttempt
from doxagent.message_bus_v2.publisher_http import joint_permits,http_budget

def quantile(values,p):
    return sorted(values)[min(len(values)-1,math.ceil(len(values)*p)-1)] if values else None

async def run(args):
    root=Path(args.directory);root.mkdir(parents=True,exist_ok=True)
    assert not (root/'bus.sqlite3').exists(),'Use a new isolated directory'
    repo=MessageBusV2Repository(root/'bus.sqlite3');bus=MessageBusV2Service(repo,enrichment_queue_enabled=True);bus.bootstrap()
    base=bus.require_source('globenewswire_massive')
    for source in repo.list_sources():repo.save_source(source.model_copy(update={'enabled':False}))
    source=base.model_copy(update={'source_id':'latency_test_massive','enabled':True,'delivery_mode':'production','advanced_dedup_enabled':False})
    repo.save_source(source)
    terms=MonitoringTermsService(repo);targets=[]
    for i in range(40):
        ticker='ZX'+chr(65+i//26)+chr(65+i%26)
        group={'groups':[{'id':'signal','any':[{'literal':ticker,'whole_word':True}]+[
            {'regex':rf'(?<!\w)never_{ticker}_{j}(?!\w)'} for j in range(14)]}]}
        definition=TickerMonitoringTerms(ticker=ticker,expected_revision=0,l1_concepts=[{'concept_id':'company','expressions':{'en':ticker}}],
            l2={'en':group},massive_l2={'en':group},definition={'relevant':'Material company news','irrelevant':'Unrelated news'})
        terms.apply(definition,actor='isolated-capacity-test')
        bus.start_ticker(ticker)
        binding=repo.get_binding(ticker+':'+source.source_id) or bus.configure_binding(ticker=ticker,source_id=source.source_id,source_parameters={},actor=UpdateActor.SYSTEM)
        targets.append((binding.binding_id,ticker,1))
    bus.live_queue=LiveQueue(bus);live=bus.live_queue.repository
    live.install()
    with repo.transaction() as db:db.execute("INSERT OR REPLACE INTO live_migrations VALUES('legacy-body-complete',?)",(utc_now().isoformat(),))
    for i in range(args.articles):
        ticker=targets[i%40][1]
        m=RawMessageInput(external_id=str(i),url=f'https://origin.invalid/isolated/{i}',
            title=f'{ticker} material investment article {i}',summary=f'Company {ticker} update {i}',published_at=utc_now(),raw_payload={'id':i})
        live.accept(live.prepare_input(source,targets,[m],observed_at=utc_now().isoformat(),unit='HEAD'))
    if args.history:
        with repo.transaction() as db:
            columns=[r[1] for r in db.execute('PRAGMA table_info(live_articles)')]
            template=db.execute('SELECT * FROM live_articles LIMIT 1').fetchone()
            values=[]
            for i in range(args.history):
                row=dict(template);row.update(article_key=f'benchmark-history-{i}',state='READY')
                values.append(tuple(row[c] for c in columns))
            db.executemany('INSERT INTO live_articles('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',values)
    if args.release_wave:
        with repo.transaction() as db:
            stamp=utc_now().isoformat()
            db.execute("UPDATE live_articles SET first_seen_at=?,first_task_at=?,ready_since=? WHERE state='FETCH_DUE'",(stamp,stamp,stamp))
    active=peak=0;client_slots={};wire={}
    class Extractor:
        async def extract(self,record):
            nonlocal active,peak
            index=int(record.url.rsplit('/',1)[-1]);host=index%20
            slot=client_slots.setdefault(host,asyncio.Semaphore(16))
            async with joint_permits(slot,http_budget('body')):
                active+=1;peak=max(peak,active);sent=utc_now();wire[index]=sent.isoformat()
                try:await asyncio.sleep(args.service)
                finally:active-=1
            content=record.title+'\n'+('The company disclosed an investment with material revenue and operating details. '*60)
            return MediaExtractionResult(record=record,content=content,final_url=record.url,
                attempts=(FetchAttempt('direct',record.url,request_started_at=sent.isoformat(),latency_ms=int(args.service*1000)),),
                diagnostics={'outcome':'FULL','pipeline_version':'body_v2.2'})
        async def close(self):pass
    stop=asyncio.Event();hub=ContentEnrichmentHub(repo,bus,extractor=Extractor(),concurrency=args.hub)
    worker=LiveDeliveryWorker(bus)
    started=time.monotonic();cpu=time.process_time()
    body=asyncio.create_task(hub.run(stop));delivery=asyncio.create_task(worker.run())
    try:
        async with asyncio.timeout(300):
            while True:
                with repo._connect() as db:
                    pending=db.execute("SELECT count(*) FROM live_articles WHERE state IN ('FETCH_DUE','FETCHING','COMMIT_DUE')").fetchone()[0]
                    fanout=db.execute('SELECT count(*) FROM live_dispatch_batches WHERE ready_at IS NOT NULL').fetchone()[0]
                if not pending and not fanout and not getattr(worker,'_fast_tasks',{}) or (
                        not pending and not fanout and all(t.done() for t in getattr(worker,'_fast_tasks',{}).values())):break
                if body.done():body.result()
                if delivery.done():delivery.result()
                await asyncio.sleep(.05)
    finally:
        stop.set();await body;delivery.cancel();await asyncio.gather(delivery,return_exceptions=True);await hub.close()
    finished=time.monotonic();rows=[]
    with repo._connect() as db:
        articles=[dict(r) for r in db.execute("SELECT article_key,first_task_at,first_fetch_at,first_seen_at,initial_result_at,outcome FROM live_articles WHERE article_key NOT LIKE 'benchmark-history-%'")]
        rows=[dict(r) for r in db.execute('SELECT d.article_key,d.consumable_at,a.initial_result_at,a.first_seen_at FROM live_deliveries d JOIN live_articles a USING(article_key) WHERE d.consumable_at IS NOT NULL')]
    def ms(a,b):return (datetime.fromisoformat(a)-datetime.fromisoformat(b)).total_seconds()*1000
    claim=[ms(a['first_fetch_at'],a['first_task_at']) for a in articles if a['first_fetch_at'] and a['first_task_at']]
    body_wall=[ms(a['initial_result_at'],a['first_task_at']) for a in articles if a['initial_result_at'] and a['first_task_at']]
    publish=[ms(r['consumable_at'],r['initial_result_at']) for r in rows if r['initial_result_at']]
    end=[ms(r['consumable_at'],r['first_seen_at']) for r in rows]
    output={'articles':args.articles,'tickers':40,'targets':args.articles*40,'history_rows':args.history,'release_wave':args.release_wave,'storage':dict(bus.storage.metrics),'fake_service_s':args.service,'hub':args.hub,
        'wall_s':finished-started,'cpu_s':time.process_time()-cpu,'peak_fake_network':peak,'published':len(rows),
        'full':sum(a['outcome']=='FULL' for a in articles),'claim_ms':{'p50':quantile(claim,.5),'p95':quantile(claim,.95)},
        'body_wall_ms':{'p50':quantile(body_wall,.5),'p95':quantile(body_wall,.95)},
        'body_to_stream_ms':{'p50':quantile(publish,.5),'p95':quantile(publish,.95)},
        'discovery_to_stream_ms':{'p50':quantile(end,.5),'p95':quantile(end,.95)},
        'scope':'temporary SQLite/Spool; real claim/dispatch/writer/Stream; 600 synthetic patterns; fake HTTP, no websites/models/Runtime'}
    print(json.dumps(output),flush=True)
    if args.output:Path(args.output).write_text(json.dumps(output,indent=2)+'\n',encoding='utf-8')
    await bus.storage.close();repo.close()
    assert len(rows)==args.articles,(len(rows),args.articles)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--directory',required=True);p.add_argument('--articles',type=int,default=160);p.add_argument('--service',type=float,default=.15);p.add_argument('--hub',type=int,default=64);p.add_argument('--output');p.add_argument('--history',type=int,default=0);p.add_argument('--release-wave',action='store_true');asyncio.run(run(p.parse_args()))
