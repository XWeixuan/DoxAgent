from ..schema import PollingConfig, SchedulerConstraints, SourceDefinition, SourceKind
from . import ADAPTER_REF, SOURCE_ID
from .schema import IrEndpointSpec
from .snowflake import LISTING_URL as SNOW_LISTING_URL, HOST as SNOW_API_HOST
from .coinbase import Q4_URL as COIN_Q4_URL, CMS_URL as COIN_CMS_URL
from ..securities_sources import SECZ_IR
from .biopharma import INVENTIVA_API, EURONEXT_PAGE
from ..aviation_sources import ARCHER_API
from .astspacemobile import LIST as ASTS_API


def initial_endpoints():
    rows = [
        (
            "intc.press",
            "INTC",
            "Intel press releases",
            "https://www.intc.com/news-events/press-releases/rss",
            "rss",
            "rss",
            ["www.intc.com"],
        ),
        (
            "mu.ir",
            "MU",
            "Micron IR",
            "https://investors.micron.com/rss/pressrelease.aspx",
            "rss",
            "rss",
            ["investors.micron.com"],
        ),
        (
            "mu.newsroom",
            "MU",
            "Micron newsroom",
            "https://www.micron.com/about/press/news",
            "html",
            "micron",
            ["www.micron.com", "investors.micron.com"],
        ),
        (
            "be.press",
            "BE",
            "Bloom Energy press releases",
            "https://investor.bloomenergy.com/rss/pressrelease.aspx",
            "rss",
            "rss",
            ["investor.bloomenergy.com"],
        ),
        (
            "cohr.corporate",
            "COHR",
            "Coherent corporate releases",
            "https://ir.coherent.com/news-events/corporate-releases",
            "html",
            "coherent",
            ["ir.coherent.com"],
        ),
        (
            "cohr.financial",
            "COHR",
            "Coherent financial releases",
            "https://ir.coherent.com/news-events/financial-releases",
            "html",
            "coherent",
            ["ir.coherent.com"],
        ),
        (
            "nbis.press",
            "NBIS",
            "Nebius press releases",
            "https://nebius.com/newsroom",
            "html",
            "nebius",
            ["nebius.com"],
        ),
        (
            "ceg.press",
            "CEG",
            "Constellation press releases",
            "https://www.constellationenergy.com/content/constellationenergy/paths/newsroom.json?sortorder=desc&limit=6&offset=1",
            "json",
            "ceg",
            ["www.constellationenergy.com"],
        ),
        (
            "rklb.ir",
            "RKLB",
            "Rocket Lab IR",
            "https://investors.rocketlabcorp.com/rss.xml",
            "rss",
            "rss",
            ["investors.rocketlabcorp.com"],
        ),
        (
            "rklb.updates",
            "RKLB",
            "Rocket Lab updates",
            "https://rocketlabcorp.com/updates/",
            "html",
            "rocketlab",
            ["rocketlabcorp.com"],
        ),
        (
            "snow.press",
            "SNOW",
            "Snowflake press releases",
            SNOW_LISTING_URL,
            "json",
            "snowflake_json",
            ["www.snowflake.com", "investors.snowflake.com", SNOW_API_HOST],
        ),
        (
            "onds.press",
            "ONDS",
            "Ondas press releases",
            "https://ir.ondas.com/rss",
            "rss",
            "rss",
            ["ir.ondas.com"],
        ),
        (
            "ionq.press",
            "IONQ",
            "IonQ press releases",
            "https://www.ionq.com/news?251779c9_page=1",
            "html",
            "ionq",
            ["www.ionq.com", "ionq.com"],
        ),
    ]
    rows.extend([
        ('xene.press','XENE','Xenon Press Releases','https://investor.xenon-pharma.com/news-events/press-releases','html','nir',['investor.xenon-pharma.com']),
        ('rgnx.press','RGNX','REGENXBIO Press Releases','https://ir.regenxbio.com/press-releases','html','nir',['ir.regenxbio.com']),
        ('prax.press','PRAX','Praxis Press Releases','https://investor.praxismedicines.com/press-releases','html','nir',['investor.praxismedicines.com']),
        ('cgem.press','CGEM','Cullinan Press Releases','https://investors.cullinantherapeutics.com/news-releases/','html','nir',['investors.cullinantherapeutics.com']),
        ('smmt.press','SMMT','Summit Press Releases','https://smmttx.com/feed/PressRelease.svc/GetPressReleaseList?LanguageId=1&bodyType=0&pressReleaseDateFilter=1&categoryId=00000000-0000-0000-0000-000000000000&year=-1&pageNumber=0&pageSize=30&includeTags=true','json','q4',['smmttx.com']),
        ('coin.blog','COIN','Coinbase Blog / Most Recent',COIN_CMS_URL,'json','coinbase_blog',['contentful.coinbase.com','www.coinbase.com','coinbase.com']),
        ('coin.ir','COIN','Coinbase IR / News',COIN_Q4_URL,'json','coinbase_q4',['investor.coinbase.com']),
        ('coin.deribit','COIN','Deribit / Exchange Updates','https://insights.deribit.com/exchange-updates/','html','deribit',['insights.deribit.com']),
          ('secz.press','SECZ','Securitize IR / News',SECZ_IR,'json','q4',['investors.securitize.io']),
        ('usar.press','USAR','USA Rare Earth / News Releases','https://investors.usare.com/news-events/news-releases','html','nir',['investors.usare.com']),
        ('uamy.press','UAMY','US Antimony / Investor Press Releases','https://usantimony.com/investors/','html','materials',['usantimony.com']),
        ('alm.press','ALM','Almonty / Market Announcements','https://almonty.com/wp-json/wp/v2/posts?per_page=40&orderby=date&order=desc&_fields=id,date_gmt,modified_gmt,link,title,categories','json','materials',['almonty.com','www.almonty.com']),
    ])
    rows.extend([
        ("laes.press", "LAES", "SEALSQ press releases", "https://www.sealsq.com/investors/news-releases", "html", "quantum", ["www.sealsq.com", "sealsq.com"]),
        ("qubt.press", "QUBT", "Quantum Computing Inc. press releases", "https://qci-us.com/news/press-releases", "html", "quantum", ["qci-us.com", "www.qci-us.com"]),
    ])
    rows.append(("achr.press","ACHR","Archer IR press releases",ARCHER_API,"json","q4",["investors.archer.com"]))
    rows.append(("asts.press","ASTS","AST SpaceMobile IR press releases",ASTS_API,"json","astspacemobile",["investors.ast-science.com","feeds.issuerdirect.com","www.accessnewswire.com"]))
    rows.append(("asts.custom","ASTS","AST SpaceMobile IR custom releases","https://feeds.issuerdirect.com/data/custom_pr_feed.json","json","astspacemobile",["feeds.issuerdirect.com","www.businesswire.com","investors.ast-science.com"]))
    from ..hims_sources import HIMS_Q4,HIMS_NEWS
    rows.extend([("hims.press","HIMS","Hims & Hers IR press releases",HIMS_Q4,"json","q4",["investors.hims.com"]),("hims.newsroom","HIMS","Hims & Hers Newsroom",HIMS_NEWS,"html","biopharma",["news.hims.com"])])
    specs = [
        IrEndpointSpec(
            endpoint_id=k,
            owner_ticker=t,
            display_name=n,
            entry_url=u,
            method=m,
            parser_ref=p,
            allowed_article_hosts=h,
        )
        for k, t, n, u, m, p, h in rows
    ]
    specs.extend([
        IrEndpointSpec(endpoint_id=t.lower()+".press", owner_ticker=t, display_name=name,
                       entry_url=url, method="html", parser_ref="nir", allowed_article_hosts=[host],
                       target_interval_seconds=20,
                       parser_parameters={"http_route":"us-standard-5", "http_method":"POST"})
        for t,name,url,host in [
            ("BHVN","Biohaven Press Releases","https://ir.biohaven.com/press-releases","ir.biohaven.com"),
            ("TARA","Protara Therapeutics Press Releases","https://ir.protaratx.com/press-releases","ir.protaratx.com"),
            ("TGTX","TG Therapeutics Press Releases","https://ir.tgtherapeutics.com/press-releases","ir.tgtherapeutics.com"),
            ("OCS","Oculis Press Releases","https://investors.oculis.com/press-releases","investors.oculis.com"),
        ]
    ])
    from ..biopharma_fifth import IGC_LIST
    specs.append(IrEndpointSpec(endpoint_id="igc.press", owner_ticker="IGC", display_name="IGC Pharma Press Releases",
        entry_url=IGC_LIST, method="json", parser_ref="biopharma", allowed_article_hosts=["investor.igcpharma.com"],
        target_interval_seconds=20, parser_parameters={"http_route":"us-standard-5"}))
    specs.extend([
        IrEndpointSpec(endpoint_id=t.lower()+".press", owner_ticker=t, display_name=name,
                       entry_url=url, method="html", parser_ref="nir", allowed_article_hosts=[host],
                       target_interval_seconds=20,
                       parser_parameters={"http_route":"us-standard-5", "http_method":"POST"})
        for t,name,url,host in [
            ("ANNX","Annexon News Releases","https://ir.annexonbio.com/news-releases/","ir.annexonbio.com"),
            ("ORKA","Oruka Therapeutics Press Releases","https://ir.orukatx.com/news-events/press-releases","ir.orukatx.com"),
            ("MNOV","MediciNova News Releases","https://investors.medicinova.com/news-releases","investors.medicinova.com"),
            ("BIOA","BioAge Labs Press Releases","https://ir.bioagelabs.com/news-events/press-releases","ir.bioagelabs.com"),
        ]
    ])
    specs.extend([
        IrEndpointSpec(endpoint_id=t.lower()+'.press', owner_ticker=t, display_name=n,
                       entry_url=u, method='html', parser_ref='nir', allowed_article_hosts=[h],
                       target_interval_seconds=2,
                       parser_parameters={'http_route':'direct','http_method':'POST'})
        for t,n,u,h in [
            ('GPCR','Structure Therapeutics Press Releases','https://ir.structuretx.com/press-releases','ir.structuretx.com'),
            ('ABSI','Absci News Releases','https://investors.absci.com/news-and-events/news-releases','investors.absci.com'),
            ('KOD','Kodiak Sciences News Releases','https://ir.kodiak.com/news-releases','ir.kodiak.com'),
        ]
    ])
    specs.extend([
        IrEndpointSpec(endpoint_id='iva.press', owner_ticker='IVA', display_name='Inventiva Official Press Releases',
                       entry_url=INVENTIVA_API, method='json', parser_ref='biopharma',
                       allowed_article_hosts=['inventivapharma.com'], target_interval_seconds=5,
                       parser_parameters={'http_route':'direct'}),
        IrEndpointSpec(endpoint_id='iva.euronext', owner_ticker='IVA', display_name='Euronext Inventiva Company Press Releases',
                       entry_url=EURONEXT_PAGE, method='html', parser_ref='biopharma',
                       allowed_article_hosts=['live.euronext.com'], target_interval_seconds=5,
                       date_timezone='Europe/Paris',
                       parser_parameters={'http_route':'de-standard-1','http_method':'POST'}),
    ])
    specs = [
        s.model_copy(update={"fallback_urls": ["https://investors.rocketlabcorp.com/news"]})
        if s.endpoint_id == "rklb.ir"
        else s
        for s in specs
    ]
    stdlib_hosts = {
        "mu.ir": ["investors.micron.com"],
        "mu.newsroom": ["investors.micron.com"],
        "be.press": ["investor.bloomenergy.com"],
        "rklb.updates": ["rocketlabcorp.com"],
    }
    specs = [
        s.model_copy(
            update={
                "parser_parameters": {"urllib_hosts": stdlib_hosts[s.endpoint_id]},
                "revision": 2,
            }
        )
        if s.endpoint_id in stdlib_hosts
        else s
        for s in specs
    ]
    specs = [s.model_copy(update={"target_interval_seconds":5}) if s.owner_ticker in {"LAES","QUBT","ACHR"} else s for s in specs]
    specs = [s.model_copy(update={"parser_parameters":{**s.parser_parameters,"http_route":"us-standard-5",
                "publication_date_only":True,"include_revision":True}}) if s.owner_ticker=="ACHR" else s for s in specs]
    specs = [s.model_copy(update={"target_interval_seconds":20,"parser_parameters":{
        **s.parser_parameters,"http_route":"us-standard-5"}}) if s.owner_ticker == "ASTS" else s for s in specs]
    specs = [s.model_copy(update={'revision': 4}) if s.endpoint_id == 'snow.press' else s for s in specs]
    specs = [s.model_copy(update={'target_interval_seconds':20,'parser_parameters':{
        **s.parser_parameters,'http_route':'us-standard-5' if s.owner_ticker=='SMMT' else 'direct',
        **({'http_method':'POST'} if s.parser_ref=='nir' else {}),
    }}) if s.owner_ticker in {'XENE','RGNX','PRAX','CGEM','SMMT'} else s for s in specs]
    specs = [s.model_copy(update={'target_interval_seconds':20,'parser_parameters':{
        **s.parser_parameters,
        **({'http_route':'us-standard-5'} if s.endpoint_id in {'coin.blog','coin.ir'} else {}),
    }}) if s.owner_ticker=='COIN' else s for s in specs]
    specs = [s.model_copy(update={'target_interval_seconds':20,'parser_parameters':{
        **s.parser_parameters,'http_route':'us-standard-5',
    }}) if s.owner_ticker=='SECZ' else s for s in specs]
    specs = [s.model_copy(update={'target_interval_seconds':20,'parser_parameters':{
        **s.parser_parameters,
        **({'http_method':'POST'} if s.owner_ticker in {'USAR','UAMY'} else {}),
    }}) if s.owner_ticker in {'USAR','UAMY','ALM'} else s for s in specs]
    specs = [s.model_copy(update={'parser_parameters': {
        **s.parser_parameters, 'body_http_route': 'us-standard-5',
    }}) if s.endpoint_id == 'snow.press' else s for s in specs]
    specs = [s.model_copy(update={'parser_parameters': {
        **s.parser_parameters, 'http_route': 'sg-standard-1',
    }, 'revision': max(3, s.revision)}) if s.endpoint_id == 'rklb.updates' else s for s in specs]
    specs = [s.model_copy(update={"parser_parameters": {**s.parser_parameters, "subscriber_tickers": ["FLY"]}})
             if s.endpoint_id in {"asts.press", "asts.custom"} else s for s in specs]
    from ..nuclear_health_sources import Q4_QUERY
    specs.extend([
        IrEndpointSpec(endpoint_id="leu.press",owner_ticker="LEU",display_name="Centrus News Releases",
            entry_url="https://investors.centrusenergy.com/news-releases",method="html",parser_ref="nir",
            allowed_article_hosts=["investors.centrusenergy.com"],target_interval_seconds=20,
            parser_parameters={"http_route":"us-standard-5"}),
        *[IrEndpointSpec(endpoint_id=t.lower()+".press",owner_ticker=t,display_name=name,
            entry_url="https://"+host+"/feed/PressRelease.svc/GetPressReleaseList?"+Q4_QUERY,
            method="json",parser_ref="q4",allowed_article_hosts=[host],target_interval_seconds=20,
            parser_parameters={"http_route":"us-standard-5","include_revision":True,"midnight_date_only":True})
          for t,host,name in [("TEM","investors.tempus.com","Tempus Press Releases"),("NTRA","investor.natera.com","Natera News")]]
    ])
    specs.append(IrEndpointSpec(
        endpoint_id="fly.press", owner_ticker="FLY", display_name="Firefly Investor News",
        entry_url="https://investors.fireflyspace.com/news", method="html", parser_ref="nir",
        allowed_article_hosts=["investors.fireflyspace.com"], target_interval_seconds=20,
        parser_parameters={"http_route": "us-standard-5"},
    ))
    specs=[s.model_copy(update={"target_interval_seconds":20,"parser_parameters":{**s.parser_parameters,**({"http_route":"us-standard-5"} if s.endpoint_id=="hims.press" else {})}}) if s.owner_ticker=="HIMS" else s for s in specs]
    specs.extend([
        IrEndpointSpec(endpoint_id="aur.press", owner_ticker="AUR", display_name="Aurora IR Press Releases",
            entry_url="https://ir.aurora.tech/news-events/press-releases", method="html", parser_ref="mobility_datacenter",
            allowed_article_hosts=["ir.aurora.tech"], target_interval_seconds=20),
        IrEndpointSpec(endpoint_id="aur.newsroom", owner_ticker="AUR", display_name="Aurora Corporate Newsroom",
            entry_url="https://aurora.tech/newsroom/", method="json", parser_ref="mobility_datacenter",
            allowed_article_hosts=["aurora.tech", "ir.aurora.tech"], target_interval_seconds=20,
            parser_parameters={"publication_date_only": True}),
        IrEndpointSpec(endpoint_id="apld.press", owner_ticker="APLD", display_name="Applied Digital Press Releases",
            entry_url="https://ir.applieddigital.com/news-events/press-releases", method="html", parser_ref="mobility_datacenter",
            allowed_article_hosts=["ir.applieddigital.com"], target_interval_seconds=20),
    ])
    # Accepted 2026-12-18 repairs; retain all later endpoints and cadence.
    repaired_parameters = {'cohr.corporate': {'http_route': 'de-standard-1'},
     'cohr.financial': {'http_route': 'de-standard-1'},
     'rklb.ir': {'http_rss_race': True, 'http_route': 'de-standard-1'},
     'xene.press': {'http_route': 'de-standard-1', 'http_method': 'POST'},
     'rgnx.press': {'http_route': 'de-standard-1', 'http_method': 'POST'},
     'orka.press': {'http_route': 'nl-standard-2', 'http_method': 'POST'},
     'prax.press': {'http_route': 'de-standard-1', 'http_method': 'POST'},
     'cgem.press': {'http_route': 'de-standard-1', 'http_method': 'POST'},
     'usar.press': {'http_method': 'POST', 'http_route': 'de-standard-1'},
     'gpcr.press': {'http_route': 'de-standard-1', 'http_method': 'POST'},
     'absi.press': {'http_route': 'de-standard-1', 'http_method': 'POST'},
     'kod.press': {'http_route': 'de-standard-1', 'http_method': 'POST'}}
    specs = [s.model_copy(update={"parser_parameters": {**s.parser_parameters, **repaired_parameters[s.endpoint_id]}})
             if s.endpoint_id in repaired_parameters else s for s in specs]
    leu_contract = {'entry_url': 'https://investors.centrusenergy.com/feed/PressRelease.svc/GetPressReleaseList?LanguageId=1&bodyType=0&pressReleaseDateFilter=1&categoryId=00000000-0000-0000-0000-000000000000&year=-1&pageNumber=0&pageSize=40&includeTags=true',
     'method': 'json',
     'parser_ref': 'q4',
     'parser_parameters': {'http_route': 'sg-standard-1',
                           'midnight_date_only': True,
                           'include_revision': True}}
    specs = [s.model_copy(update=leu_contract) if s.endpoint_id == "leu.press" else s for s in specs]
    from ..biopharma_sixth import ir_endpoints
    specs.extend(ir_endpoints())
    return [s.model_copy(update={
        'parser_parameters': {**s.parser_parameters, 'http_rss_race': True},
        'revision': max(3, s.revision),
    }) if s.endpoint_id in {'intc.press', 'mu.ir', 'be.press', 'rklb.ir', 'onds.press'} else s
        for s in specs]


def initial_source():
    return SourceDefinition(
        source_id=SOURCE_ID,
        display_name="企业 IR / Press Releases",
        kind=SourceKind.API,
        adapter_ref=ADAPTER_REF,
        scheduler_group=SOURCE_ID,
        scheduler_constraints=SchedulerConstraints(
            max_concurrency=6, minimum_request_gap_seconds=0
        ),
        default_polling_config=PollingConfig(target_interval_seconds=30),
        default_parameters={"endpoints": [s.model_dump(mode="json") for s in initial_endpoints()]},
        parameter_schema={
            "type": "object",
            "properties": {
                "endpoint_ids": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "string"},
                }
            },
            "required": ["endpoint_ids"],
            "additionalProperties": False,
        },
    )
