"""Sixth biopharma cohort: native company lists on the existing HTTP lanes."""
import json
import asyncio
import re
from datetime import datetime
from html import unescape
from pathlib import Path
from urllib.parse import urlencode, urljoin
from zoneinfo import ZoneInfo

from lxml import html
from .schema import sha256_text, canonical_json

TICKERS = tuple('TNGX TVRD JSPR PHAR PRQR PEPG DRTS ORKA ALT AUTL'.split())
EURONEXT = 'https://live.euronext.com/en/listview/company-press-release/074086'
RECALLS = 'https://www.fda.gov/safety/recalls-market-withdrawals-safety-alerts'
RECALL_API = 'https://www.fda.gov/datatables/views/ajax?' + urlencode({
    'view_name':'recall_solr_index','view_display_id':'recall_datatable_block_1',
    'view_path':'/safety/recalls-market-withdrawals-safety-alerts',
    'view_base_path':'safety/recalls-market-withdrawals-safety-alerts/datatables-data',
    'start':0,'length':50,'draw':1,'order[0][column]':0,'order[0][dir]':'desc'})
DRTS_LIST = ('https://alphatau.com/wp-json/wp/v2/posts?categories=24&per_page=30&orderby=date&order=desc'
             '&_fields=id,date_gmt,modified_gmt,link,title,categories')
CUSTOM_IR = {'phar.press','prqr.press','drts.press','tngx.events','pepg.press'}
EXCLUDED = {'reuters_site_search','investing_ticker_news','investorshub_ticker_news','barrons_ticker_news'}


def ir_endpoints():
    from .corporate_ir.schema import IrEndpointSpec
    entries = [(t, name, host, path) for t,name,host,path in [
        ('TNGX','Tango News Releases','ir.tangotx.com','/news-events/news-releases'),
        ('TVRD','Tvardi Press Releases','ir.tvarditherapeutics.com','/press-releases'),
        ('JSPR','Jasper News Releases','ir.jaspertherapeutics.com','/news-events/news-releases'),
        ('PEPG','PepGen News Releases','investors.pepgen.com','/news-events/news-releases'),
        ('ALT','Altimmune Press Releases','ir.altimmune.com','/investors/press-releases'),
        ('AUTL','Autolus GCS Press Releases','autolus.gcs-web.com','/press-releases')]]
    result=[IrEndpointSpec(endpoint_id=t.lower()+'.press',owner_ticker=t,display_name=name,
        entry_url='https://'+host+path,method='html',parser_ref='biopharma' if t=='PEPG' else 'nir',allowed_article_hosts=[host],
        target_interval_seconds=20,parser_parameters={'http_route':'nl-standard-2','http_method':'POST'})
        for t,name,host,path in entries]
    result.extend(IrEndpointSpec(endpoint_id=eid,owner_ticker=t,display_name=name,entry_url=u,
        method=method,parser_ref='biopharma',allowed_article_hosts=[host]+(['cdn.sanity.io'] if t=='PHAR' else []),target_interval_seconds=20,
        date_timezone=zone,parser_parameters=params) for eid,t,name,u,host,method,zone,params in [
        ('tngx.events','TNGX','Tango Events & Presentations','https://ir.tangotx.com/news-events/events-presentations','ir.tangotx.com','html','America/New_York',{'http_route':'nl-standard-2','http_method':'POST'}),
        ('phar.press','PHAR','Pharming Press Releases — all subcategories','https://www.pharming.com/our-news','www.pharming.com','html','Europe/Amsterdam',{'http_route':'direct'}),
        ('prqr.press','PRQR','ProQR Press Releases','https://www.proqr.com/press-releases','www.proqr.com','html','UTC',{'http_route':'direct'}),
        ('drts.press','DRTS','Alpha Tau Press Releases (exclude Blog)',DRTS_LIST,'alphatau.com','json','UTC',{'http_route':'direct'}),
    ])
    return result


def extend_catalog(specs):
    """Add only this cohort, including Oruka when an older configuration owner lacks it."""
    from .corporate_ir.schema import IrEndpointSpec
    ids={s.endpoint_id for s in specs}
    result=list(specs)+[s for s in ir_endpoints() if s.endpoint_id not in ids]
    if 'orka.press' not in ids:
        result.append(IrEndpointSpec(endpoint_id='orka.press',owner_ticker='ORKA',display_name='Oruka Therapeutics Press Releases',entry_url='https://ir.orukatx.com/news-events/press-releases',method='html',parser_ref='nir',allowed_article_hosts=['ir.orukatx.com'],target_interval_seconds=20))
    return [s.model_copy(update={'parser_parameters':{**s.parser_parameters,'http_route':'nl-standard-2','http_method':'POST'}}) if s.endpoint_id=='orka.press' else s for s in result]


def text(node):
    return ' '.join(node.text_content().split())


def walk(value):
    if isinstance(value,dict):
        yield value
        for v in value.values():yield from walk(v)
    elif isinstance(value,list):
        for v in value:yield from walk(v)


def next_records(raw):
    """Read the page's own RSC payload as JSON; never execute publisher scripts."""
    doc=html.fromstring(raw);chunks=[]
    for script in doc.xpath('//script/text()'):
        if script.startswith('self.__next_f.push('):
            data=json.loads(script[len('self.__next_f.push('):-1])
            if len(data)>1 and isinstance(data[1],str):chunks.append(data[1])
    for line in ''.join(chunks).splitlines():
        try:data=json.loads(line.split(':',1)[1])
        except (ValueError,IndexError):continue  # RSC also contains text/module records.
        yield from walk(data)


def ir_rows(spec,raw):
    out=[]
    if spec.endpoint_id=='drts.press':
        for r in json.loads(raw):
            if 24 not in r.get('categories',[]):raise ValueError('drts_press_category_not_applied')
            out.append((unescape(r['title']['rendered']),r['link'],r['date_gmt']+'Z',True,'','',
                {'guid':str(r['id']),'content_hash':sha256_text(canonical_json({k:r[k] for k in ['id','modified_gmt','title']}))}))
    elif spec.endpoint_id=='phar.press':
        seen=set()
        for r in next_records(raw):
            if not all(k in r for k in ['slug','date','title','_id']):continue
            if (r.get('mediaTypeRef') or {}).get('value')!='pressRelease':continue
            if r['_id'] in seen:continue
            seen.add(r['_id'])
            out.append((r['title'],'https://www.pharming.com/our-news/'+r['slug'],r['date'],False,'','',r['_id']))
        out.sort(key=lambda r:r[2],reverse=True);out=out[:50]
    elif spec.endpoint_id=='pepg.press':
        doc=html.fromstring(raw)
        for card in doc.xpath('//article[contains(@class,"node--type-nir-news")]'):
            links=card.xpath('.//*[contains(@class,"nir-widget--news--headline")]/a')
            times=card.xpath('./time')
            if not links or not times:raise ValueError('pepgen_title_date_missing')
            # The native datetime attribute is incorrectly stuck in 2023.
            # Use the displayed publication date, later refined by the article.
            date=datetime.strptime(text(times[0]),'%d %b %y').date().isoformat()
            out.append((text(links[0]),urljoin(spec.entry_url,links[0].get('href')),date,False,'','',None))
    elif spec.endpoint_id=='prqr.press':
        doc=html.fromstring(raw)
        for a in doc.xpath('//h2/a[contains(@href,"/press-releases/")]'):
            card=a.getparent().getparent();times=card.xpath('.//time/@datetime')
            if not times:raise ValueError('proqr_publication_missing')
            stamp=datetime.strptime(times[0],'%a, %m/%d/%Y - %H:%M').replace(tzinfo=ZoneInfo('UTC'))
            out.append((text(a),urljoin(spec.entry_url,a.get('href')),stamp.isoformat(),True,'','',None))
    elif spec.endpoint_id=='tngx.events':
        doc=html.fromstring(raw)
        for a in doc.xpath('//a[starts-with(@href,"/events/event-details/")]'):
            card=a.xpath('ancestor::article[1]')
            if not card:raise ValueError('tango_event_scope_missing')
            semantic={'text':text(card[0]),'files':card[0].xpath('.//a/@href')}
            out.append((text(a),urljoin(spec.entry_url,a.get('href')),None,False,'','',
                {'content_hash':sha256_text(canonical_json(semantic)),'event_time_is_not_publication':True}))
    if not out:raise ValueError('biopharma_sixth_ir_empty_or_changed:'+spec.endpoint_id)
    return out


def euronext_rows(raw):
    doc=html.fromstring(raw);rows=[]
    for tr in doc.xpath('//tr[.//a[@data-node-nid]]'):
        company=tr.xpath('./td[contains(@class,"field-company-name")]')
        if not company or text(company[0])!='PHARMING GROUP':raise ValueError('euronext_pharming_scope_changed')
        a=tr.xpath('.//a[@data-node-nid]')[0];nid=a.get('data-node-nid')
        dates=tr.xpath('./td[contains(@class,"pub-datetime")]//span')
        if not nid.isdigit() or len(dates)!=2:raise ValueError('euronext_pharming_identity_time_missing')
        if not re.fullmatch(r'\d{2}:\d{2} CES?T',text(dates[1])):raise ValueError('euronext_timezone_changed')
        stamp=datetime.strptime(text(dates[0])+' '+text(dates[1]).split()[0],'%d %b %Y %H:%M').replace(tzinfo=ZoneInfo('Europe/Paris'))
        rows.append((text(a),'https://live.euronext.com/ajax/node/company-press-release/'+nid,stamp.isoformat(),nid))
    if not rows:raise ValueError('euronext_pharming_empty_or_changed')
    return rows


def parse_listing(recipe,spec,raw,now):
    from .technology_sources import article
    rows=[]
    if recipe.parser=='bio_phar_euronext':
        for title,url,date,nid in euronext_rows(raw):
            m=article(spec,url,title,date,now,payload={'guid':nid});m.metadata['publication_time_precision']='minute';rows.append(m)
    else:
        d=json.loads(raw)
        if not isinstance(d.get('data'),list) or 'recordsTotal' not in d:raise ValueError('fda_recalls_contract_changed')
        for cells in d['data']:
            date=html.fromstring(cells[0]).xpath('//time/@datetime')
            links=html.fromstring('<div>'+cells[1]+'</div>').xpath('.//a[@href]')
            if not links or not date:raise ValueError('fda_recalls_title_time_missing')
            a=links[0];title='FDA Recall: '+text(a)+' — '+unescape(cells[2])+' — '+unescape(cells[4])
            m=article(spec,urljoin(RECALLS,a.get('href')),title,date[0],now,summary=unescape(cells[5]))
            # The native index exposes a date normalized to ET midnight, not an exact release instant.
            m.publication_time_basis='DATE';m.metadata['publication_time_precision']='day';rows.append(m)
    return rows


def subscription_ids(sources,ticker):
    metadata=json.loads(Path(__file__).with_name('source_catalog.json').read_text(encoding='utf8'))['sources']
    ids={'corporate_ir_press_releases','fda_release','stat_biotech_trials','fiercebiotech_biotech','endpoints_biopharma'}
    ids.update(s.source_id for s in sources if s.delivery_mode=='production' and metadata.get(s.source_id,{}).get('applicability')=='GLOBAL' and s.source_id not in EXCLUDED)
    if ticker in {'PHAR','AUTL'}:ids.add('ema_chmp_highlights')
    if ticker=='PHAR':ids.add('euronext_pharming')
    if ticker=='AUTL':ids.update({'cms_medicare_coverage','cms_newsroom'})
    from .polling_cadence import RETIRED_SOURCES
    return ids-set(RETIRED_SOURCES)


async def drts_body(reader,spec,job,record):
    from .corporate_ir.body import inspect_article
    from doxagent.monitoring.media_enrichment import MediaExtractionResult, FetchAttempt
    from html import escape
    nid=job.message.raw_payload.get('guid','')
    if not str(nid).isdigit():raise ValueError('drts_article_id_missing')
    async with reader.slots:
        c=await reader.http.fetch(spec,url='https://alphatau.com/wp-json/wp/v2/posts/'+str(nid))
    if c.status!=200:
        return MediaExtractionResult(record=record,http_status=c.status,reason='drts_article_http_'+str(c.status),diagnostics={'outcome':'UNAVAILABLE'})
    d=json.loads(c.body)
    if d.get('link')!=record.url or 24 not in d.get('categories',[]) or d.get('content',{}).get('protected'):
        raise ValueError('drts_body_identity_or_type_changed')
    document='<article><h1>'+escape(unescape(d['title']['rendered']))+'</h1>'+d['content']['rendered']+'</article>'
    candidate,quality,reason=inspect_article(document,record.url,job.message.title)
    return MediaExtractionResult(record=record,content=candidate.text if candidate else None,final_url=record.url,
        http_status=200,reason=reason if not candidate else None,extraction_method='ir_native_wp_complete_body',
        attempts=[FetchAttempt('direct',c.url,final_url=c.url,status_code=c.status,request_started_at=c.request_started_at)],
        diagnostics={'outcome':quality,'body_source':'wordpress_content_rendered','publisher_published_at':d['date_gmt']+'Z'})

async def scoped_body(reader,spec,job,record):
    """Complete native Pharming document or typed Tango event, including linked PDFs."""
    from html import escape
    from doxagent.monitoring.media_enrichment import MediaExtractionResult, FetchAttempt
    from doxagent.content_enrichment.release_text import release_text, cut_document
    from doxagent.content_enrichment.quality import title_match
    from .corporate_ir.body import inspect_article
    from .fintech_body import pdf_text
    async with reader.slots:
        c=await reader.http.fetch(spec,url=record.url)
    def result(content=None,quality='PARTIAL',reason=None,method='ir_native_scoped_document'):
        return MediaExtractionResult(record=record,content=content,final_url=record.url,http_status=c.status,
            reason=reason,extraction_method=method,attempts=[FetchAttempt('direct',record.url,final_url=c.url,status_code=c.status,request_started_at=c.request_started_at)],
            diagnostics={'outcome':quality,'body_source':method})
    if c.status!=200:return result(quality='UNAVAILABLE',reason='ir_native_http_'+str(c.status))
    doc=html.fromstring(c.body)
    headings=doc.xpath('//h1')
    if spec.endpoint_id=='phar.press':
        if not any(title_match(text(n),record.title) for n in headings):return result(reason='pharming_title_mismatch')
        files=list(dict.fromkeys(a.get('href') for a in doc.xpath('//a[contains(@href,".pdf")]') if 'english' in text(a).lower()))
        nodes=doc.xpath('//main//div[contains(@class,"[&>p]:mb-5")]')
    else:
        nodes=doc.xpath('//article[contains(@class,"node--type-nir-event")]')
        if len(nodes)!=1 or record.title.casefold() not in text(nodes[0]).casefold():return result(reason='tango_event_identity_missing')
        files=list(dict.fromkeys(urljoin(record.url,a) for a in nodes[0].xpath('.//a/@href') if '/static-files/' in a or a.lower().endswith('.pdf')))
    if not nodes or any(cut_document(c.body,n) for n in nodes):return result(reason='native_release_scope_incomplete')
    native='\n\n'.join(release_text(n) for n in nodes)
    if files:
        pdfs=[]
        for url in files:
            # Only the publisher's declared English document / event presentation.
            if spec.endpoint_id=='phar.press' and not url.startswith('https://cdn.sanity.io/files/7cfy8hie/production/'):
                return result(reason='pharming_pdf_identity_changed')
            async with reader.slots:attachment=await reader.http.fetch(spec,url=url,binary=True)
            data=attachment.raw_bytes or b''
            if attachment.status!=200 or not data.startswith(b'%PDF-'):return result(reason='ir_native_pdf_unavailable')
            try:body=await asyncio.to_thread(pdf_text,data)
            except ValueError:return result(reason='ir_native_pdf_ocr_required')
            pdfs.append(body)
        if spec.endpoint_id=='phar.press':
            if not title_match(pdfs[0][:2400],record.title):return result(reason='pharming_pdf_title_mismatch')
            return result('\n\n'.join(pdfs),'FULL',method='ir_official_english_pdf')
        return result(record.title+'\n\n'+native+'\n\n'+'\n\n'.join(pdfs),'FULL',method='ir_event_and_complete_presentations')
    if spec.endpoint_id=='tngx.events':
        if not nodes[0].xpath('.//time|.//*[contains(@class,"field--name-field-nir-event-start-date") or contains(@class,"event-date")]'):
            return result(reason='tango_event_date_missing')
        return result(record.title+'\n\n'+native,'SHORT_FULL',method='ir_complete_event_details')
    wrapped='<article><h1>'+escape(record.title)+'</h1>'+''.join(html.tostring(n,encoding='unicode') for n in nodes)+'</article>'
    candidate,quality,reason=inspect_article(wrapped,record.url,record.title)
    return result(candidate.text if candidate else None,quality,reason if not candidate else None)
