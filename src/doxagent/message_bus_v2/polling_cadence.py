"""Approved first-round collection cadence, 2026-11-11; no admission/identity changes."""

from .retired_sources import REPLACEMENTS

RETIRED_SOURCES = frozenset({
    "tikhub_x_search", "tikhub_x_user_posts", "globenewswire_semiconductors_rss",
    "stocktwits_messages", "observability_vendors_official_rss", "newswire_rss",
    *REPLACEMENTS,
})

SOURCE_INTERVALS = {'airspaceforces_space': 20,
 'ans_nuclear_newswire': 20,
 'army_news_releases': 20,
 'army_news_rss': 20,
 'aviationweek_rocketlab': 20,
 'aws_platform_marketplace_rss': 20,
 'barrons_ticker_news': 20,
 'benzinga_news': 15,
 'breakingdefense_space': 20,
 'canary_media': 20,
 'corporate_ir_press_releases': 20,
 'crn_cloud_security_datacenter': 20,
 'darpa_news': 20,
 'data_center_frontier': 20,
 'dcd_energy_ticker': 20,
 'dcd_infrastructure_rss': 20,
 'defensescoop_drones': 20,
 'defensescoop_space': 20,
 'digitimes_tw_rss': 20,
 'dod_contracts': 20,
 'dod_releases': 20,
 'doe_energy_news': 20,
 'enterprise_apps_official_rss': 20,
 'etnews_rss': 20,
 'finnhub_company_news': 30,
 'financial_times_massive': 20,
 'google_news_search_rss': 20,
 'huggingnews_rss': 20,
 'ibkr_news': 20,
 'investing_ticker_news': 30,
 'investorshub_ticker_news': 30,
 'ionq_nautilus_rss': 20,
 'ionq_quantum_actors_rss': 20,
 'iridium_press_releases': 20,
 'lakehouse_platform_official_rss': 20,
 'nasa_2026_releases': 20,
 'national_quantum_initiative': 20,
 'nbis_official_actor_rss': 20,
 'nist_news': 20,
 'nrc_event_notifications': 20,
 'nrc_news_releases': 20,
 'nro_press_releases': 20,
 'nsf_news': 20,
 'optical_systems_official_rss': 20,
 'power_engineering_energy': 20,
 'power_magazine_energy': 20,
 'quantum_computing_report': 20,
 'quantum_insider': 20,
 'register_software_cloud_security': 20,
 'sdxcentral_news': 30,
 'sec_edgar': 10,
 'shephard_uncrewed': 20,
 'siliconangle_ai': 20,
 'siliconangle_software': 20,
 'spacecom_launches': 20,
 'ssc_newsroom': 20,
 'technews_hardware': 20,
 'thefly_ticker_news': 30,
 'the_information_massive': 20,
 'thelec_semiconductors_rss': 20,
 'tomshardware_rss': 20,
 'trendforce_news': 20,
 'trendforce_press_releases': 20,
 'unmannedairspace_counteruas': 20,
 'utility_dive': 20,
 'venturebeat_ai': 20,
 'venturebeat_software': 20,
 'wccftech_hardware': 20,
 'world_nuclear_news': 20,
 'yahoo_finance_news': 30}

IR_INTERVALS = {'be.press': 30, 'ceg.press': 20, 'cohr.corporate': 20, 'cohr.financial': 20, 'intc.press': 20, 'mu.ir': 30, 'mu.newsroom': 20, 'nbis.press': 20, 'onds.press': 20, 'rklb.ir': 20, 'rklb.updates': 20, 'snow.press': 20}

# New industry publishers use the current shared HTTP cadence, not the old 60s seed.
from .fintech_sources import CATALOG as FINTECH_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in FINTECH_CATALOG})
from .biopharma_sources import CATALOG as BIOPHARMA_CATALOG
from .securities_sources import CATALOG as SECURITIES_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in SECURITIES_CATALOG})
IR_INTERVALS['secz.press'] = 20
from .materials_sources import CATALOG as MATERIALS_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in MATERIALS_CATALOG})
from .mobility_datacenter_sources import CATALOG as MD_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in MD_CATALOG})
IR_INTERVALS.update({key:20 for key in ("aur.press","aur.newsroom","apld.press")})
from .nuclear_health_sources import CATALOG as NH_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in NH_CATALOG})
IR_INTERVALS.update({t.lower()+".press":20 for t in ("LEU","TEM","NTRA")})
from .fly_sources import CATALOG as FLY_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in FLY_CATALOG})
from .hims_sources import CATALOG as HIMS_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in HIMS_CATALOG})
IR_INTERVALS.update({t.lower()+'.press':20 for t in ('USAR','UAMY','ALM')})
SOURCE_INTERVALS.update({s.source_id:20 for s in BIOPHARMA_CATALOG})
from .quantum_sources import CATALOG as QUANTUM_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in QUANTUM_CATALOG})
from .aviation_sources import CATALOG as AVIATION_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in AVIATION_CATALOG})
from .space_sources import CATALOG as SPACE_CATALOG
SOURCE_INTERVALS.update({s.source_id:20 for s in SPACE_CATALOG})
IR_INTERVALS.update({t.lower()+'.press':20 for t in ('XENE','RGNX','PRAX','CGEM','SMMT')})
IR_INTERVALS.update({'coin.blog':20,'coin.ir':20,'coin.deribit':20})

def unit_interval(source, unit, base):
    if source.source_id == 'corporate_ir_press_releases' and not unit.startswith('TAIL:'):
        interval = source.default_parameters.get('endpoint_intervals', {}).get(unit.removeprefix('IR:'))
        if interval is not None:
            return max(1, int(interval))
    if source.source_id == 'bloomberg_massive' and unit.removeprefix('TEST:') == 'WIRE:realtime':
        return min(10, base)
    # Legacy IR parsing copies the binding period over every endpoint spec.
    # Preserve the two explicitly rate-limited endpoint floors in actual scheduling.
    if source.source_id == "corporate_ir_press_releases" and unit.removeprefix("TAIL:") in {
        "IR:be.press", "IR:mu.ir"
    }:
        return max(30, base)
    # The existing shared feed unit is stable; one slow endpoint must not slow siblings.
    if source.source_id == "enterprise_apps_official_rss":
        from .schema import sha256_text
        if unit == "FEED:" + sha256_text("https://newsroom.workday.com/press-releases?pagetemplate=rss")[:24]:
            return max(30, base)
    return base


def source_defaults(source):
    if source.source_id not in SOURCE_INTERVALS:
        return source
    updates = {"default_polling_config": source.default_polling_config.model_copy(
        update={"target_interval_seconds": SOURCE_INTERVALS[source.source_id]})}
    if source.source_id == "corporate_ir_press_releases":
        parameters = dict(source.default_parameters)
        parameters["endpoints"] = [{**entry, "target_interval_seconds": IR_INTERVALS.get(
            entry["endpoint_id"], entry["target_interval_seconds"])} for entry in parameters["endpoints"]]
        updates["default_parameters"] = parameters
    return source.model_copy(update=updates)
