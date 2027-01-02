"""Apply this cohort's approved subscriptions; never start tickers or invent terms."""
import argparse,json,os,sqlite3
from pathlib import Path
from doxagent.message_bus_v2.biopharma_sixth import TICKERS as EXPANSION_TICKERS, subscription_ids
from doxagent.message_bus_v2.biopharma_sources import initial_sources
from doxagent.message_bus_v2.biopharma_disclosures import EXCLUDED
from doxagent.message_bus_v2.corporate_ir.catalog import initial_endpoints
from doxagent.message_bus_v2.monitoring_terms import MonitoringTermsService
from doxagent.message_bus_v2.massive_relevance import massive_configured
from doxagent.message_bus_v2.repository import MessageBusV2Repository
from doxagent.message_bus_v2.service import MessageBusV2Service
from doxagent.message_bus_v2.schema import UpdateActor,utc_now
from doxagent.settings import DoxAgentSettings
IR='corporate_ir_press_releases'
REASON='User-approved sixth biopharma cohort; preserve terms and initialization state'

def configure(bus,tickers=EXPANSION_TICKERS):
    repo=bus.repository
    states={t:repo.get_ticker_state(t) for t in tickers}
    terms={t:MonitoringTermsService(repo).get(t) for t in tickers}
    result={}
    with repo.atomic_intake():
        if repo.get_source('euronext_pharming') is None:
            bus.register_source(next(s for s in initial_sources() if s.source_id=='euronext_pharming'))
        source=bus.require_source(IR)
        entries=list(source.default_parameters['endpoints']);present={e['endpoint_id'] for e in entries}
        specs=[s for s in initial_endpoints() if s.owner_ticker in EXPANSION_TICKERS]
        entries.extend(s.model_dump(mode='json') for s in specs if s.endpoint_id not in present)
        # The existing Oruka endpoint is retained; only its failed HTTP exit is repaired.
        entries=[{**e,'parser_parameters':{**e.get('parser_parameters',{}),'http_route':'nl-standard-2','http_method':'POST'}} if e['endpoint_id']=='orka.press' else e for e in entries]
        intervals=dict(source.default_parameters.get('endpoint_intervals',{}))
        for s in specs:intervals.setdefault(s.endpoint_id,20)
        params={**source.default_parameters,'endpoints':entries,'endpoint_intervals':intervals}
        if params!=source.default_parameters:bus.update_source(IR,{'default_parameters':params},actor=UpdateActor.USER,reason=REASON)
        for ticker in tickers:
            approved=subscription_ids(repo.list_sources(),ticker);deferred=[]
            for sid in sorted(approved):
                s=bus.require_source(sid);current=repo.get_binding(ticker+':'+sid)
                p=None
                if sid==IR:
                    p={**(current.source_parameters if current else {}),'endpoint_ids':sorted(set((current.source_parameters.get('endpoint_ids',[]) if current else [])+[e.endpoint_id for e in specs if e.owner_ticker==ticker]))}
                ready=bool(terms[ticker])
                if s.acquisition_mode.value=='massive_distribution':ready=massive_configured(terms[ticker][1] if terms[ticker] else None,s.content_language or 'en')
                enabled=ready or s.acquisition_mode.value not in {'by_search','by_distribution','massive_distribution'}
                if not enabled:deferred.append(sid)
                if current is None:
                    bus.configure_binding(ticker=ticker,source_id=sid,source_parameters=p,enabled=enabled,polling={**s.default_polling_config.model_dump(mode='json'),'enabled':enabled},actor=UpdateActor.SYSTEM,reason=REASON)
                else:
                    patch={}
                    if current.enabled!=enabled:patch['enabled']=enabled
                    if current.polling.enabled!=enabled:patch['polling']={**current.polling.model_dump(mode='json'),'enabled':enabled}
                    if p is not None and p!=current.source_parameters:patch['source_parameters']=p
                    if patch:bus.update_binding(current.binding_id,patch,actor=UpdateActor.USER,reason=REASON)
            for sid in EXCLUDED:
                if repo.get_binding(ticker+':'+sid):bus.delete_binding(ticker+':'+sid,actor=UpdateActor.USER,reason=REASON)
            assert states[ticker]==repo.get_ticker_state(ticker)
            assert terms[ticker]==MonitoringTermsService(repo).get(ticker)
            result[ticker]={'bound_sources':sorted(approved),'waiting_for_terms':deferred,'state':states[ticker].status.value if states[ticker] else None,'ir_endpoints':[e.endpoint_id for e in specs if e.owner_ticker==ticker]}
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--apply", action="store_true")
    p.add_argument("--receipt", type=Path, required=True)
    args = p.parse_args()
    settings = DoxAgentSettings()
    repo = MessageBusV2Repository(settings.message_bus_v2_sqlite_path, initialize=False)
    try:
        if not args.apply:
            print(
                json.dumps(
                    {t: sorted(subscription_ids(repo.list_sources(), t)) for t in EXPANSION_TICKERS}
                )
            )
            return
        os.umask(0o077)
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        backup = args.receipt.with_name("before.private.json")
        if not backup.exists():
            backup.write_text(
                json.dumps(
                    {
                        "ir": repo.get_source(IR).model_dump(mode="json"),
                        "bindings": [
                            b.model_dump(mode="json")
                            for t in EXPANSION_TICKERS
                            for b in repo.list_bindings(ticker=t)
                        ],
                    }
                ),
                encoding="utf8",
            )
        result = {
            "at": utc_now().isoformat(),
            "live": configure(MessageBusV2Service(repo)),
            "candidates": {},
        }
        path = settings.ticker_initialization_control_path
        if path and Path(path).is_file():
            from doxagent.ticker_initialization.configuration import CandidateConfiguration

            with sqlite3.connect(
                Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1
            ) as db:
                runs = db.execute(
                    "SELECT r.id,r.ticker FROM initialization_runs r "
                    "JOIN ticker_operations o ON o.run_id=r.id "
                    "WHERE r.ticker IN (?,?,?,?,?,?,?,?,?,?)",
                    EXPANSION_TICKERS,
                ).fetchall()
            for iid, ticker in runs:
                candidate = CandidateConfiguration(repo.path, iid, ticker)
                candidate.prepare()
                result["candidates"][iid] = configure(
                    MessageBusV2Service(candidate.candidate), (ticker,)
                )
                candidate.candidate.close()
                candidate.live.close()
        args.receipt.write_text(json.dumps(result, indent=2), encoding="utf8")
        print(json.dumps(result))
    finally:
        repo.close()


if __name__ == "__main__":
    main()
