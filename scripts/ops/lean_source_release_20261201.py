"""Work-package overlays on actual running component images."""
import sys
import dynamic_ownership_release as release

PACKAGES = {
    'ir_metadata': {'v2-message-collector':['message_bus_v2/collection_plane/store.py']},
    'ir_intel_route': {'v2-message-collector':['message_bus_v2/rss_http_race.py']},
    'ir_body_evidence': {'v2-content-enrichment':['message_bus_v2/corporate_ir/body.py']},
    'ir_runtime_trace': {'v2-scheduler':['persistent_runtime_v2/service.py','persistent_runtime_v2/w3_context.py'], 'v2-content-enrichment':['message_bus_v2/corporate_ir/http.py']},
    'ir_latency': {'v2-message-collector':['message_bus_v2/corporate_ir/http.py','message_bus_v2/polling_cadence.py','message_bus_v2/rss_http_race.py','message_bus_v2/collection_plane/worker.py'], 'v2-message-bus':['message_bus_v2/collection_plane/store.py'], 'v2-content-enrichment':['message_bus_v2/corporate_ir/http.py','message_bus_v2/corporate_ir/body.py','message_bus_v2/live_repository.py']},
    'bus_route': {'v2-message-bus':['message_bus_v2/http_routes.py']},
    'body_timing': {'v2-content-enrichment':['content_enrichment/managed.py','content_enrichment/transport.py','content_enrichment/pipeline.py','message_bus_v2/technology_sources.py','message_bus_v2/technology_body.py']},
    'google': {'v2-message-collector': ['message_bus_v2/publisher_http.py']},
    'benzinga': {'v2-message-collector': ['message_bus_v2/adapters.py', 'message_bus_v2/benzinga_batch.py',
                                       'message_bus_v2/collection_plane/worker.py']},
    'barrons': {'v2-message-collector': ['message_bus_v2/barrons_listing.py', 'message_bus_v2/industry_sources.py',
                                       'message_bus_v2/collection_plane/worker.py','message_bus_v2/collection_plane/store.py']},
    'investing': {'v2-site-access': ['site_strategy/governance_models.py','site_strategy/governance_repository.py',
                                     'site_strategy/service.py','site_strategy/runtime.py']},
    'ibkr': {'v2-message-collector': ['message_bus_v2/ibkr_news.py','message_bus_v2/collection_plane/worker.py',
                                    'message_bus_v2/collection_plane/store.py']},
    'quality_metrics': {'v2-message-collector': ['message_bus_v2/toms_rss.py','message_bus_v2/publisher_http.py',
                                               'message_bus_v2/industry_sources.py'],
                        'v2-api':['api_v2/article_samples.py'],
                        'v2-site-access':['site_strategy/service.py']},
    'history': {'v2-initialization':['cdecr_integration/historical_loader.py','message_bus_v2/benzinga_batch.py'],
                'v2-cdecr-executor':['cdecr_integration/historical_loader.py','message_bus_v2/benzinga_batch.py'],
                'v2-message-bus':['message_bus_v2/adapters.py','message_bus_v2/benzinga_batch.py','message_bus_v2/http_routes.py'],
                'v2-content-enrichment':['message_bus_v2/publisher_http.py','message_bus_v2/toms_rss.py']},
}

if __name__ == '__main__':
    package = sys.argv.pop(1)
    if package == 'history' and sys.argv[1] == 'deploy':
        import subprocess
        code="import sqlite3; from doxagent.settings import DoxAgentSettings; c=sqlite3.connect('file:'+DoxAgentSettings().ticker_initialization_control_path+'?mode=ro',uri=True); print(c.execute(\"select count(*) from initialization_attempts where json_extract(payload,'$.status') not in ('SUCCEEDED','FAILED','CANCELLED')\").fetchone()[0])"
        active=int(subprocess.check_output(['docker','exec','doxagent-v2-v2-initialization-1','python','-c',code],text=True))
        if active:
            raise RuntimeError('Initialization is active; retain frozen running work and defer this overlay')
    release.FILES_BY_ROLE = {role: ['src/doxagent/' + p for p in paths]
                             for role, paths in PACKAGES[package].items()}
    release.ROLES = list(release.FILES_BY_ROLE)
    if package == 'investing':
        release.ENV_BY_ROLE={'v2-site-access':{'DOXAGENT_SITE_ACCESS_BROWSER_MAX_PAGES':'10'}}
    release.main()
