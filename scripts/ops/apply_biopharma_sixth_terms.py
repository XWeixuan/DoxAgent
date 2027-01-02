"""Apply the supplied zip without rewriting its expressions or bypassing initialization."""
import argparse
import hashlib
import json
import os
import sqlite3
import zipfile
from pathlib import Path

from doxagent.message_bus_v2.biopharma_sixth import TICKERS
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService, TickerMonitoringTerms, validate_terms, language_requirements
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.schema import AcquisitionMode, UpdateActor, utc_now
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.polling_cadence import RETIRED_SOURCES
from doxagent.settings import DoxAgentSettings

MODES={AcquisitionMode.BY_SEARCH,AcquisitionMode.BY_DISTRIBUTION,AcquisitionMode.MASSIVE_DISTRIBUTION}


def read_inputs(path):
    result={}
    with zipfile.ZipFile(path) as archive:
        for name in archive.namelist():
            if not name.endswith('.json'):continue
            raw=archive.read(name);terms=TickerMonitoringTerms.model_validate_json(raw)
            if terms.ticker in result:raise ValueError('Duplicate input ticker')
            validate_terms(terms,{'en'})
            result[terms.ticker]=(terms,hashlib.sha256(raw).hexdigest())
    if set(result)!=set(TICKERS):raise ValueError('Input must contain exactly the approved ten tickers')
    return result


def semantic(value):return value.model_dump(mode='json',exclude={'expected_revision'})


def configure(repo,inputs,backup,*,tickers=TICKERS,apply=False):
    service=MonitoringTermsService(repo);bus=MessageBusV2Service(repo)
    sources={s.source_id:s for s in repo.list_sources()};report={};before={}
    with repo.atomic_intake():
        prepared={}
        for ticker in tickers:
            current=service.get(ticker);value,digest=inputs[ticker]
            value=value.model_copy(update={'expected_revision':current[0] if current else 0})
            # The existing editor contract initializes full Massive from Fast only
            # when absent, and preserves an existing full map on a Fast-only edit.
            value,_=service.prepare(value)
            bindings=[b for b in repo.list_bindings(ticker=ticker) if not b.tombstoned_at and b.source_id not in RETIRED_SOURCES and sources[b.source_id].delivery_mode=='production' and sources[b.source_id].acquisition_mode in MODES]
            active=[sources[b.source_id].model_copy(update={'enabled':True}) for b in bindings]
            projected=[b.model_copy(update={'enabled':True}) for b in bindings]
            validate_terms(value,set(language_requirements(active,projected)))
            for lang in language_requirements(active,projected,massive=True):
                if not value.massive_l2.get(lang):raise ValueError('Missing Massive rules: '+ticker+':'+lang)
            state=repo.get_ticker_state(ticker)
            before[ticker]={'terms':current[1].model_dump(mode='json') if current else None,'state':state.model_dump(mode='json') if state else None,'bindings':[b.model_dump(mode='json') for b in repo.list_bindings(ticker=ticker)]}
            prepared[ticker]=(value,digest,bindings)
        if apply and not backup.exists():
            backup.parent.mkdir(parents=True,exist_ok=True)
            with backup.open('x',encoding='utf8') as f:
                os.chmod(backup,0o600);json.dump(before,f,ensure_ascii=False)
        for ticker,(value,digest,bindings) in prepared.items():
            current=service.get(ticker);changed=not current or semantic(value)!=semantic(current[1])
            if apply and changed:service.apply(value,actor='user:biopharma-sixth-20270102')
            switches=[]
            for binding in bindings:
                source=bus.require_source(binding.source_id)
                if not source.enabled or not source.default_polling_config.enabled:
                    switches.append('source:'+source.source_id)
                    if apply:bus.update_source(source.source_id,{'enabled':True,'default_polling_config':{**source.default_polling_config.model_dump(mode='json'),'enabled':True}},actor=UpdateActor.USER,reason=__doc__)
                if not binding.enabled or not binding.polling.enabled:
                    switches.append(binding.binding_id)
                    if apply:bus.update_binding(binding.binding_id,{'enabled':True,'polling':{**binding.polling.model_dump(mode='json'),'enabled':True}},actor=UpdateActor.USER,reason=__doc__)
            state=repo.get_ticker_state(ticker)
            assert (state.model_dump(mode='json') if state else None)==before[ticker]['state']
            saved=service.get(ticker)
            if apply:assert semantic(saved[1])==semantic(value)
            report[ticker]={'revision':saved[0] if saved else 0,'terms_changed':changed,'input_sha256':digest,'switch_changes':switches,'term_source_count':len(bindings),'state':state.status.value if state else 'NOT_STARTED','x_accounts':value.x_accounts,'massive_full_preserved':bool(current and 'massive_l2' not in inputs[ticker][0].model_fields_set)}
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--zip',type=Path,required=True);p.add_argument('--receipt',type=Path,required=True);p.add_argument('--apply',action='store_true');args=p.parse_args()
    inputs=read_inputs(args.zip);os.umask(0o077);settings=DoxAgentSettings();repo=MessageBusV2Repository(settings.message_bus_v2_sqlite_path,initialize=False)
    try:
        result={'at':utc_now().isoformat(),'live':configure(repo,inputs,args.receipt.with_name('terms-before.private.json'),apply=args.apply),'candidates':{}}
        control=settings.ticker_initialization_control_path
        if args.apply and control and Path(control).is_file():
            from doxagent.ticker_initialization.configuration import CandidateConfiguration
            with sqlite3.connect(Path(control).resolve().as_uri()+'?mode=ro',uri=True,timeout=1) as db:
                runs=db.execute('SELECT r.id,r.ticker FROM initialization_runs r JOIN ticker_operations o ON o.run_id=r.id WHERE r.ticker IN ('+','.join('?' for t in TICKERS)+')',TICKERS).fetchall()
            for iid,ticker in runs:
                c=CandidateConfiguration(repo.path,iid,ticker)
                try:
                    c.prepare();result['candidates'][iid]=configure(c.candidate,inputs,args.receipt.with_name(iid+'-terms-before.private.json'),tickers=(ticker,),apply=True)
                finally:c.candidate.close();c.live.close()
        args.receipt.parent.mkdir(parents=True,exist_ok=True);args.receipt.write_text(json.dumps(result,indent=2),encoding='utf8');print(json.dumps(result))
    finally:repo.close()


if __name__=='__main__':main()
