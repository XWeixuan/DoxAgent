"""Repair approved global subscriptions; no industry expansion or ticker activation."""
import argparse
import json
import os
from pathlib import Path

from cdecr.kb_v2 import V2KnowledgeBase
from doxagent.settings import DoxAgentSettings
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService, TickerMonitoringTerms

# Effective listing AND publisher BODY paths, including browser fallbacks.
NON_CHROME = {'access_newswire_massive', 'businesswire_massive',
              'corporate_ir_press_releases', 'ibkr_news', 'sec_edgar',
              'thefly_ticker_news', 'x_official_posts'}
PAGES = {'USAR': 'inflection-point-acquisition-ii', 'SECZ': 'cantor-equity-partners-ii-inc'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--receipt', type=Path, required=True)
    args = parser.parse_args()
    repo = MessageBusV2Repository(DoxAgentSettings().message_bus_v2_sqlite_path, initialize=False)
    service = MessageBusV2Service(repo)
    terms = MonitoringTermsService(repo)
    import doxagent.message_bus_v2 as package
    catalog = json.loads(Path(package.__file__).with_name('source_catalog.json').read_text(encoding='utf-8'))
    general = {sid for sid, meta in catalog['sources'].items() if meta['applicability'] == 'GLOBAL' and repo.get_source(sid) and repo.get_source(sid).enabled}
    desired = {'USAR': general, 'UAMY': general & NON_CHROME}
    kb = V2KnowledgeBase()
    report = {'desired': {t: sorted(v) for t,v in desired.items()}, 'terms': {}, 'bindings': []}
    # Initializations installed no governed terms. Use existing company identities,
    # not an invented industry research scope; preserve any concurrently added terms.
    prepared = {}
    for ticker in ['SECZ','USAR','UAMY']:
        if terms.get(ticker):
            continue
        company = next(x for x in kb.lookup('companies', ticker, limit=8) if x.external_id == 'COMPANY_'+ticker)
        literals = [company.name, ticker]
        rule = {'groups': [{'id': 'company_identity', 'any': [{'literal': v, 'whole_word': True} for v in literals]}]}
        prepared[ticker] = TickerMonitoringTerms.model_validate(dict(ticker=ticker, expected_revision=0,
            l1_concepts=[dict(concept_id='company',expressions={'en':company.name})],
            l2={'en':rule}, massive_l2={'en':rule},
            x_accounts={'UAMY':['nyse_uamy']}.get(ticker, []),
            definition=dict(relevant=f'Facts about {company.name} ({ticker}), its business, financing, products, operations, management and regulation.',
                            irrelevant='Unrelated entities, incidental ticker strings or general industry commentary without a company fact.')))
        report['terms'][ticker] = company.name
    if not args.apply:
        print(json.dumps(report)); return
    os.umask(0o077);args.receipt.parent.mkdir(parents=True,exist_ok=True)
    backup=args.receipt.with_name('before.private.json')
    if backup.exists(): raise RuntimeError('receipt already exists; inspect before reapplying')
    backup.write_text(json.dumps(dict(bindings=[b.model_dump(mode='json') for t in ['SECZ','USAR','UAMY'] for b in repo.list_bindings(ticker=t)],
        terms={t: f[1].model_dump(mode='json') if (f:=terms.get(t)) else None for t in ['SECZ','USAR','UAMY']})))
    before_secz={b.binding_id:b.source_id for b in repo.list_bindings(ticker='SECZ')}
    with repo.atomic_intake():
        for ticker, value in prepared.items():
            if terms.get(ticker): raise RuntimeError('terms changed during preflight')
            terms.apply(value,actor='source-maintenance-20261130')
        for ticker, sources in desired.items():
            for b in repo.list_bindings(ticker=ticker):
                if ticker=='UAMY' and b.source_id not in NON_CHROME:
                    service.delete_binding(b.binding_id,actor=UpdateActor.USER,reason='User requires no CDP/Playwright in listing or BODY')
                    report['bindings'].append({'binding':b.binding_id,'action':'removed'})
            for sid in sorted(sources):
                b=repo.get_binding(ticker+':'+sid)
                if sid=='corporate_ir_press_releases':
                    report['bindings'].append({'binding':ticker+':'+sid,'action':'pending_verified_official_endpoint'});continue
                parameters = None
                if sid=='investing_ticker_news':parameters={'listing_url':'https://www.investing.com/equities/'+PAGES[ticker]+'-news'}
                if b is None:
                    service.configure_binding(ticker=ticker,source_id=sid,source_parameters=parameters,actor=UpdateActor.USER,reason='Approved global subscription portfolio')
                    report['bindings'].append({'binding':ticker+':'+sid,'action':'added'})
                elif parameters:
                    service.update_binding(b.binding_id,{'source_parameters':{**b.source_parameters,**parameters}},actor=UpdateActor.USER,reason='Verified publisher instrument locator')
        b=repo.get_binding('SECZ:investing_ticker_news')
        service.update_binding(b.binding_id,{'source_parameters':{**b.source_parameters,'listing_url':'https://www.investing.com/equities/'+PAGES['SECZ']+'-news'}},actor=UpdateActor.USER,reason='Verified SECZ instrument locator; preserve subscription selection')
    assert before_secz=={b.binding_id:b.source_id for b in repo.list_bindings(ticker='SECZ')}
    args.receipt.write_text(json.dumps(report,indent=2));print(json.dumps(report))


if __name__=='__main__':main()
