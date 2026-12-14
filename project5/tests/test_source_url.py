import pytest
import httpx
from backend.services.source_url import normalize_source_url
from backend.services.collector import Collector, CollectorConfig

def test_url_normalization():
    assert normalize_source_url(' http://127.0.0.1:9000/ ')=='http://127.0.0.1:9000/jobs'
    assert normalize_source_url('https://example.org/api/jobs')=='https://example.org/api/jobs'
    for value in ['file:///data/jobs.json','http://user:secret@example.org/jobs','http://example.org/jobs?page=1','abc']:
        with pytest.raises(ValueError): normalize_source_url(value)

@pytest.mark.asyncio
async def test_custom_endpoint_is_requested_over_http():
    urls=[]
    def respond(request):
        urls.append(str(request.url))
        return httpx.Response(200,json={'page':1,'page_size':200,'total':1,'data':[{'job_id':'demo'}]})
    collector=Collector('http://example.org',endpoint_url='http://example.org/api/recruitment')
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        data=await collector.fetch_page(client,1)
    assert data['total']==1
    assert urls==['http://example.org/api/recruitment?page=1&page_size=200']
