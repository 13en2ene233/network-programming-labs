import asyncio
import json
import httpx
import pytest
from backend.services.arbeitnow import ENDPOINT, map_record, source_job_id
from backend.services.collector import Collector, CollectorConfig
from backend.services.source_url import normalize_source_url
from backend.services.etl import clean_records


def test_mapping_preserves_raw_and_does_not_invent_salary_or_skills():
    row = dict(slug='long-slug-'*40, title='Developer', company_name='Example',
               location='Berlin', created_at=1700000000, description='<p>Python</p>', tags=['IT'])
    original = json.dumps(row)
    mapped = map_record(row)
    cleaned, issues = clean_records([(1, mapped)])
    assert json.dumps(row) == original
    assert len(source_job_id(row)) <= 100
    assert cleaned[0]['city'] == 'Berlin'
    assert cleaned[0]['company'] == 'Example'
    assert cleaned[0]['salary_min'] is None and not cleaned[0]['salary_valid']
    assert cleaned[0]['skills'] == []
    assert cleaned[0]['publish_date'].isoformat() == '2023-11-14'
    assert map_record({})['publish_date'] is None
    assert normalize_source_url('https://arbeitnow.com/') == ENDPOINT
    assert normalize_source_url('http://127.0.0.1:9000') == 'http://127.0.0.1:9000/jobs'


def test_snapshot_uses_real_bytes_retries_and_never_follows_next_link():
    async def run():
        attempts = []
        calls = []
        payload = {'data':[{'slug':'a','title':'Developer'}],
                   'links':{'next':'https://unrelated.invalid/page2'}}
        def respond(request):
            calls.append(request)
            return httpx.Response(503) if len(calls) == 1 else httpx.Response(200,json=payload)
        config = CollectorConfig(concurrency=1,timeout=25,rate_limit=1000,page_size=250,backoff=0)
        collector = Collector(ENDPOINT,config,on_attempt=attempts.append,endpoint_url=ENDPOINT)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result = await collector.run(client)
        assert result['status'] == 'completed' and result['total_pages'] == 1
        assert result['raw_record_count'] == 1
        assert len(calls) == 2 and dict(calls[0].url.params) == {'page':'1'}
        assert attempts[0].failure_reason == 'http_503'
        assert json.loads(attempts[1].body) == payload
        assert attempts[1].retry_count == 1
    asyncio.run(run())


def test_invalid_external_response_exhausts_finite_retries():
    async def run():
        attempts=[]
        collector=Collector(ENDPOINT,CollectorConfig(max_attempts=2,rate_limit=1000,backoff=0),
                            endpoint_url=ENDPOINT,on_attempt=attempts.append)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request:httpx.Response(200,json={'data':'bad'}))) as client:
            result=await collector.run(client)
        assert result['status']=='failed'
        assert len(attempts)==2 and attempts[-1].retry_exhausted
        assert all(a.failure_reason=='invalid_response' for a in attempts)
    asyncio.run(run())


@pytest.mark.parametrize('mode,limit,reason,status,expected',[
    ('normal',10,'last_page','completed',3),
    ('normal',2,'max_pages_reached','partial_failed',2),
    ('repeat',10,'repeated_page','partial_failed',2),
    ('foreign',10,'request_failed','failed',0),
    ('wrong_page',10,'request_failed','failed',0),
    ('failure',10,'request_failed','partial_failed',1),
    ('empty',10,'last_page','completed',1),
    ('empty_next',10,'empty_page_with_next','partial_failed',1),
])
def test_multi_page_termination(mode,limit,reason,status,expected):
    async def run():
        attempts=[]
        def respond(request):
            page=int(request.url.params['page'])
            if mode=='failure' and page==2:
                return httpx.Response(503)
            rows=[] if mode in ('empty','empty_next') else [{'slug':str(1 if mode=='repeat' else page)}]
            following=f'{ENDPOINT}?page={page+1}' if page<3 else None
            if mode=='foreign': following='https://example.org/?page=2'
            if mode=='empty': following=None
            return httpx.Response(200,json={'data':rows,'meta':{'current_page':0 if mode=='wrong_page' else page},'links':{'next':following}})
        collector=Collector(ENDPOINT,CollectorConfig(max_attempts=2,rate_limit=1000,backoff=0),
            endpoint_url=ENDPOINT,scope='all_pages',max_pages=limit,on_attempt=attempts.append)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            result=await collector.run(client)
        assert result['stop_reason']==reason and result['status']==status
        assert result['success_pages']==expected
        assert all(a.request_url.startswith(ENDPOINT+'?page=') for a in attempts)
        if mode=='normal' and limit==10:
            assert [a.page for a in attempts]==[1,2,3]
            assert result['raw_record_count']==3
            assert [json.loads(a.body)['meta']['current_page'] for a in attempts]==[1,2,3]
    asyncio.run(run())


def test_api_options_validate_limits():
    from backend.routers.admin import SourceInput
    from pydantic import ValidationError
    assert SourceInput(url=ENDPOINT,scope='all_pages',max_pages=100).max_pages==100
    for value in (0,501):
        with pytest.raises(ValidationError):
            SourceInput(url=ENDPOINT,max_pages=value)
