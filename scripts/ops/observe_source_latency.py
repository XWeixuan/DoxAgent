"""Bounded read-only acceptance snapshot. No permanent diagnostic writes."""
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from datetime import datetime,timezone,timedelta


def main():
    if hasattr(os,'nice'):os.nice(15)
    mode=sys.argv[1] if len(sys.argv)>1 else 'bus'
    until=sys.argv[3] if len(sys.argv)>3 else datetime.now(timezone.utc).isoformat()
    since=sys.argv[2] if len(sys.argv)>2 else (datetime.now(timezone.utc)-timedelta(minutes=30)).isoformat()
    from doxagent.settings import DoxAgentSettings
    settings=DoxAgentSettings()
    path={'bus':settings.message_bus_v2_sqlite_path,'acq':str(Path(settings.message_bus_v2_sqlite_path).with_name('acquisition.sqlite3')),
          'site':settings.site_access_sqlite_path}[mode]
    db=sqlite3.connect(Path(path).as_uri()+'?mode=ro',uri=True,timeout=.5);db.row_factory=sqlite3.Row
    db.execute('PRAGMA query_only=ON');db.execute('PRAGMA busy_timeout=500')
    queries=[]
    def q(sql,args=(),seconds=2):
        start=time.monotonic();db.set_progress_handler(lambda:int(time.monotonic()-start>seconds),10000)
        try:
            rows=[dict(r) for r in db.execute(sql,args)]
            queries.append({'seconds':round(time.monotonic()-start,4),'rows':len(rows)})
            return rows
        finally:db.set_progress_handler(None,0)
    output={'mode':mode,'since':since,'until':until,'at':datetime.now(timezone.utc).isoformat(),'queries':queries}
    if mode=='bus':
        rows=q('SELECT article_key,source_id,first_seen_at,first_task_at,first_fetch_at,initial_request_at,initial_result_at,'
            'initial_outcome,outcome,state,last_error,admission_deferrals,admission_wait_ms,attempt,fetch_round,execution_spent_ms,attempts_json,'
            'fetch_total,full_total,cache_total,work_kind,recovery_wait_started_at,recovery_retry_count '
            'FROM live_articles INDEXED BY live_article_observed WHERE first_seen_at>=? AND first_seen_at<? ORDER BY first_seen_at LIMIT 201',(since,until),5)
        output['truncated']=len(rows)>200;output['articles']=rows[:200]
        output['deliveries']=[];output['inputs']=[];output['compact_target_states']={}
        io_bytes=0
        from doxagent.v2_read.content_files import ContentFiles
        files=ContentFiles(Path(path).parent/'native-files')
        for offset in range(0,len(output['articles']),100):
            keys=json.dumps([r['article_key'] for r in output['articles'][offset:offset+100]])
            output['deliveries']+=q('SELECT d.article_key,d.ticker,d.source_id,d.created_at,d.consumable_at,d.state,d.last_error '
                'FROM json_each(?) k CROSS JOIN live_deliveries d ON d.article_key=k.value',(keys,))
            for table in ('live_dispatch_batches','live_negative_facts'):
                for row in q('SELECT d.targets_json FROM json_each(?) k CROSS JOIN '+table+' d ON d.article_key=k.value',(keys,)):
                    for target in json.loads(row['targets_json']).values():
                        state=target['state'];output['compact_target_states'][state]=output['compact_target_states'].get(state,0)+1
            for r in q('SELECT a.article_key,a.input_ref FROM json_each(?) k CROSS JOIN live_articles a ON a.article_key=k.value',(keys,)):
                value=json.loads(r['input_ref'])
                if isinstance(value,dict) and '$doxagent_content_v1' in value:
                    if value['bytes']>256*1024 or io_bytes+value['bytes']>16*1024*1024:continue
                    raw=files.read_all(value['$doxagent_content_v1']);io_bytes+=len(raw);value=json.loads(raw)
                metadata=value.get('metadata') or {}
                output['inputs'].append({'article_key':r['article_key'],'published_at':value.get('published_at'),
                    'publication_time_basis':value.get('publication_time_basis'),
                    'pipeline_trace':metadata.get('pipeline_trace'),'collection_provenance':metadata.get('collection_provenance')})
            time.sleep(.01)
        output['input_bytes_read']=io_bytes
        output['pending']=q("SELECT source_id,state,count(*) n,min(first_seen_at) oldest FROM live_articles WHERE state IN ('FETCH_DUE','FETCHING','COMMIT_DUE') GROUP BY source_id,state")
    elif mode=='acq':
        output['works']=q('SELECT work_id,source_id,unit,state_json,health_json FROM collector_work LIMIT 2500')
        for work in output['works']:
            state=json.loads(work['state_json'])
            work['state_json']=json.dumps({key:state.get(key) for key in ('updated_at','last_dispatch_at','last_stage_timings','schedule_interval_seconds','target_due_at')})
            health=json.loads(work['health_json'])
            if isinstance(health.get('http_timing'),dict):health['http_timing'].pop('capacity_snapshot',None)
            work['health_json']=json.dumps(health)
        output['hours']=q('SELECT * FROM collector_hour INDEXED BY collector_hour_time WHERE hour>=? AND hour<? ORDER BY hour',
            (since[:13],until[:13]+'z'))
        output['inbox']=q('SELECT capture_id,source_id,unit,observed_at,committed_at,not_before,last_error FROM capture_inbox ORDER BY not_before LIMIT 100')
    else:
        output['events']=q('SELECT * FROM access_events INDEXED BY access_events_utc_time WHERE julianday(occurred_at)>=julianday(?) '
            'AND julianday(occurred_at)<julianday(?) ORDER BY julianday(occurred_at) DESC LIMIT 12001',(since,until),5)
        output['truncated']=len(output['events'])>12000
        output['hourly']=q('SELECT * FROM access_hourly_summaries WHERE julianday(hour)>=julianday(?) AND julianday(hour)<julianday(?)',(since,until))
    db.close();print(json.dumps(output,separators=(',',':')))

if __name__=='__main__':main()
