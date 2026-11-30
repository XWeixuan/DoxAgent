from doxagent.message_bus_v2.corporate_ir.parsers import parse_listing
from doxagent.message_bus_v2.corporate_ir.schema import IrEndpointSpec
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest


def test_only_dated_company_press_rows_are_admitted():
    spec=IrEndpointSpec(endpoint_id='uamy.press',owner_ticker='UAMY',display_name='UAMY press',
        entry_url='https://usantimony.com/investors/',method='html',parser_ref='usantimony',
        allowed_article_hosts=['usantimony.com'])
    def card(date, title, url):
        return f'<div class="elementor-element e-con-full e-flex e-con e-child"><div class="elementor-widget elementor-widget-heading"><div class="elementor-heading-title">{date}</div></div><div class="elementor-widget elementor-widget-heading"><div><a href="{url}">{title}</a></div></div></div>'
    raw='<html><title>Investors</title><div class="e-loop-item press-release type-press-release">'+card('November 12, 2026','Quarterly results','/wp-content/uploads/2026/results.pdf')+'</div><div class="type-presentation">'+card('November 23, 2026','Presentation','/wp-content/uploads/deck.pdf')+'</div></html>'
    rows, following=parse_listing(spec,raw)
    assert [m.title for m in rows]==['Quarterly results']
    assert rows[0].publication_time_basis=='DATE'
    assert following is None


@pytest.mark.asyncio
@pytest.mark.parametrize('text,expected', [
    ('United States Antimony quarterly results revenue 40 million dollars.', 'FULL'),
    (None, 'PARTIAL'),
    ('Unrelated industrial company technical presentation document.', 'PARTIAL'),
])
async def test_public_ir_pdf_preserves_text_and_rejects_ocr_or_wrong_document(text, expected):
    from tests.test_fintech_sources import pdf
    from doxagent.message_bus_v2.corporate_ir.body import IrBodyReader
    from doxagent.message_bus_v2.corporate_ir.http import Capture
    from doxagent.monitoring.media_enrichment import MediaEnrichmentRecord
    title='United States Antimony quarterly results'
    url='https://usantimony.com/wp-content/uploads/results.pdf'
    spec=IrEndpointSpec(endpoint_id='uamy.press',owner_ticker='UAMY',display_name='UAMY press',
        entry_url='https://usantimony.com/investors/',method='html',parser_ref='usantimony',allowed_article_hosts=['usantimony.com'])
    job=SimpleNamespace(binding=SimpleNamespace(ticker='UAMY'),message=SimpleNamespace(
        title=title,metadata={'ir_endpoint_spec':spec.model_dump(mode='json')}))
    record=MediaEnrichmentRecord('test','test','corporate_ir_press_releases','UAMY',title,'',url)
    raw=pdf(text)
    reader=IrBodyReader(SimpleNamespace(fetch=AsyncMock(return_value=Capture(200,url,'',{},len(raw),raw))))
    result=await reader.extract(job,record)
    assert result.diagnostics['outcome']==expected
    if expected=='FULL':assert '40 million' in result.content
