import asyncio,json
from pathlib import Path
import httpx,pytest
from backend.services.collector import Collector,CollectorConfig
from backend.services.source_url import normalize_source_url
from backend.services.etl import clean_records
ENDPOINT='https://www.ncss.cn/student/jobs/jobslist/ajax/'

def fixture(page=1):
    return json.loads((Path(__file__).parent/'fixtures'/f'ncss-page-{page}.json').read_bytes())

def test_ncss_url_and_mapping():
    from backend.services.ncss import map_record
    assert normalize_source_url('https://www.ncss.cn/student/jobs/index.html')==ENDPOINT
    raw=fixture()['data']['list'][0];before=json.dumps(raw)
    mapped=map_record(raw);rows,issues=clean_records([(1,mapped)])
    assert json.dumps(raw)==before
    assert rows[0]['salary_min']==5000 and rows[0]['salary_max']==15000
    assert rows[0]['education']=='本科'
    assert rows[0]['skills']==[]
    assert map_record({'jobId':'x','lowMonthPay':0,'highMonthPay':0})['salary'] is None
    assert map_record({'jobId':'x','lowMonthPay':20,'highMonthPay':10})['salary']=='20K-10K'

@pytest.mark.parametrize('mode,reason,count', [('last','last_page',20),('cap','max_pages_reached',10),('repeat','repeated_page',20),('bad','request_failed',0)])
def test_ncss_paging(mode,reason,count):
    async def run():
        attempts=[];calls=[]
        def respond(request):
            calls.append(request)
            p=int(request.url.params['offset'])
            assert request.url.params['limit']=='10'
            data=fixture(1 if mode=='repeat' else p)
            data['data']['pagenation'].update(count=20,total=2,offset=p)
            if mode=='bad':data['flag']=False
            return httpx.Response(200,json=data)
        c=Collector(ENDPOINT,CollectorConfig(concurrency=1,page_size=10,rate_limit=1000,backoff=0),endpoint_url=ENDPOINT,scope='all_pages',max_pages=1 if mode=='cap' else 2,on_attempt=attempts.append)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:r=await c.run(client)
        assert r['stop_reason']==reason
        assert r['raw_record_count']==count
        assert r['status']==('completed' if mode=='last' else 'failed' if mode=='bad' else 'partial_failed')
        if mode=='bad':assert len(calls)==3 and attempts[-1].retry_exhausted
        else:assert json.loads(attempts[0].body)['data']['list'][0]['jobId']==fixture()['data']['list'][0]['jobId']
    asyncio.run(run())

def test_original_records_persist_and_trace(monkeypatch):
    from sqlalchemy import create_engine,MetaData,BigInteger,Integer,select
    from sqlalchemy.orm import sessionmaker
    from backend.models import Base,Source,CollectionRun,RawRecord,RawRequest,now
    from backend.services import persistence
    from backend.services.collector import RequestAttempt
    from backend.services.trace import raw_trace
    from types import SimpleNamespace
    engine=create_engine('sqlite://')
    metadata=MetaData()
    for t in Base.metadata.sorted_tables:
        copy=t.to_metadata(metadata)
        for column in copy.columns:
            if isinstance(column.type,BigInteger):column.type=Integer()
    metadata.create_all(engine)
    session=sessionmaker(engine)
    monkeypatch.setattr(persistence,'Session',session)
    with session.begin() as db:
        db.add(Source(id=1,name='ncss',base_url=ENDPOINT));db.flush()
        db.add(CollectionRun(id='test_ncss',source_id=1,config={}))
    body=(Path(__file__).parent/'fixtures/ncss-page-1.json').read_bytes()
    attempt=RequestAttempt(page=1,request_url=ENDPOINT+'?offset=1&limit=10',collected_at=now().isoformat(),http_status=200,elapsed_ms=1,response_size=len(body),record_count=10,response_hash='test',success=True,failure_reason=None,retry_count=0,retry_exhausted=False,body=body)
    persistence.DatabaseEvidence(SimpleNamespace(run_id='test_ncss')).persist(attempt)
    with session() as db:
        records=list(db.scalars(select(RawRecord).order_by(RawRecord.ordinal)))
        assert len(records)==10
        assert records[0].raw_json==fixture()['data']['list'][0]
        assert records[0].source_job_id.startswith('ncss_')
        trace=raw_trace(db,records[0].id)
        assert trace['source']['name']=='ncss'
        assert trace['original_job_url'].startswith('https://www.ncss.cn/student/jobs/')
        assert trace['original_job_url'].endswith('/detail.html')
    engine.dispose()

@pytest.mark.parametrize('mutate',[
    lambda d:d['data']['pagenation'].update(offset=2),
    lambda d:d['data']['pagenation'].update(total=999),
    lambda d:d['data']['list'][0].update(jobId=''),
])
def test_rejects_invalid_metadata(mutate):
    from backend.services.ncss import validate
    data=fixture();mutate(data)
    with pytest.raises(ValueError):validate(data,1,10)
