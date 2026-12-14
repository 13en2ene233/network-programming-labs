import html
import json
import pytest
from backend.services.mohrss_adapter import parse,inspect_page,restricted,job_id

def page(rows):
    return '<input id="findjoblist" value="'+html.escape(json.dumps(rows))+'">'

def test_safe_parse():
    rows,_=parse(page([{'acb200':123,'aca112':'岗位','aae004':'联系人','aae005':'13812345678','aab004':'公司'}]))
    assert rows==[{'acb200':123,'aca112':'岗位','aab004':'公司'}]
    assert job_id(rows[0])=='123'

@pytest.mark.parametrize('status,body',[(403,''),(429,''),(401,''),(200,'请输入验证码'),(200,'访问受限')])
def test_restrictions(status,body): assert restricted(status,body)

def test_parse_failure():
    with pytest.raises(ValueError,match='parse_failure'): parse('<html>oops</html>')

def test_etl_missing_id_does_not_change_other_ids():
    from backend.services.mohrss import clean_records
    rows,_=clean_records([(1,{'acb200':123,'aca112':'岗位'}),(2,{'aca112':'岗位'})])
    assert rows[0]['source_job_id']=='123'

def test_replay_and_reordered_replay():
    first=[{'acb200':1},{'acb200':2}]
    for rows in (first,list(reversed(first))):
        assert inspect_page(rows,[first,[{'acb200':3}]])[1]=='repeated_page_stop'

def test_duplicates_missing_and_empty():
    metrics,reason=inspect_page([{'acb200':1},{'acb200':1},{}],[[{'acb200':1},{'acb200':2}]])
    assert reason is None
    assert metrics==dict(within_page_duplicate_ids=1,cross_page_duplicate_ids=2,empty_ids=1,empty_titles=3,empty_companies=3)
    assert inspect_page([],[])[1]=='empty_page'
    assert inspect_page([{'acb200':x} for x in range(21)],[])[1]=='page_size_exceeded'

@pytest.fixture
def collector(monkeypatch,tmp_path):
    from contextlib import nullcontext
    from sqlalchemy import create_engine,MetaData,BigInteger,Integer
    from sqlalchemy.orm import sessionmaker
    from backend.models import Base,Source
    from backend.services import mohrss_collector as module
    engine=create_engine('sqlite:///'+str(tmp_path/'checkpoint.sqlite'))
    metadata=MetaData()
    for table in Base.metadata.sorted_tables:
        clone=table.to_metadata(metadata)
        for column in clone.columns:
            if isinstance(column.type,BigInteger): column.type=Integer()
    metadata.create_all(engine)
    factory=sessionmaker(engine,expire_on_commit=False)
    with factory.begin() as db: db.add(Source(name='mohrss',base_url='test'))
    monkeypatch.setattr(module,'Session',factory)
    monkeypatch.setattr(module,'exclusive_work',nullcontext)
    monkeypatch.setattr(module,'RAW_DIR',tmp_path/'raw')
    monkeypatch.setattr(module.time,'sleep',lambda _:None)
    yield module,factory
    engine.dispose()

def test_durable_resume(collector):
    import httpx
    from sqlalchemy import select,func
    from backend.models import RawRequest,RawRecord,CollectionRun
    module,factory=collector;calls=[]
    def handler(request):
        n=int(request.url.params['pageNo']);calls.append(n)
        return httpx.Response(200,text=page([{'acb200':n,'aca112':'岗位','aab004':'公司'}]))
    transport=httpx.MockTransport(handler)
    run=module.collect(max_pages=3,stop_after=2,transport=transport)
    module.collect(run,transport=transport)
    assert calls==[1,2,3]
    with factory() as db:
        assert db.get(CollectionRun,run).status=='completed'
        assert db.scalar(select(func.count()).select_from(RawRecord))==3
        assert db.scalar(select(func.count()).select_from(RawRequest))==3

@pytest.mark.parametrize('status,content,reason',[(429,'','access_restriction_stop'),(403,'','access_restriction_stop'),(200,'请输入验证码','access_restriction_stop'),(200,'not a list','parse_failure'),(200,page([]),'empty_page')])
def test_stop_never_retries_or_new_run(collector,status,content,reason):
    import httpx
    from backend.models import CollectionRun
    module,factory=collector;calls=[]
    def handler(request):
        calls.append(str(request.url));return httpx.Response(status,text=content)
    transport=httpx.MockTransport(handler)
    run=module.collect(max_pages=3,transport=transport)
    assert len(calls)==1
    with factory() as db: assert db.get(CollectionRun,run).error==reason
    with pytest.raises(ValueError): module.collect(run,transport=transport)
    with pytest.raises(ValueError): module.collect(transport=transport)
    assert len(calls)==1

def test_timeout_manual_resume_and_replay_stop(collector):
    import httpx
    from backend.models import CollectionRun
    module,factory=collector;calls=[]
    def handler(request):
        n=int(request.url.params['pageNo']);calls.append(n)
        if calls==[1,2]: raise httpx.ReadTimeout('test',request=request)
        return httpx.Response(200,text=page([{'acb200':1}]))
    transport=httpx.MockTransport(handler)
    run=module.collect(max_pages=3,transport=transport)
    module.collect(run,transport=transport)
    assert calls==[1,2,2]
    with factory() as db: assert db.get(CollectionRun,run).error=='repeated_page_stop'

def test_interruption_before_commit_repeats_only_unfinished_page(collector):
    import httpx
    from sqlalchemy import select
    from backend.models import CollectionRun,RawRequest
    module,factory=collector;calls=[]
    def handler(request):
        n=int(request.url.params['pageNo']);calls.append(n)
        if calls==[1,2]: raise KeyboardInterrupt('simulated process interruption')
        return httpx.Response(200,text=page([{'acb200':n}]))
    transport=httpx.MockTransport(handler)
    with pytest.raises(KeyboardInterrupt): module.collect(max_pages=3,transport=transport)
    with factory() as db: run=db.scalar(select(CollectionRun.id))
    module.collect(run,transport=transport)
    assert calls==[1,2,2,3]
    with factory() as db:
        attempts=list(db.scalars(select(RawRequest).where(RawRequest.page==2).order_by(RawRequest.id)))
        assert attempts[0].failure_reason=='interrupted_before_commit'
        assert attempts[1].success and attempts[1].retry_count==1

def test_hard_caps(collector):
    module,_=collector
    for n,interval in ((51,2),(0,2),(50,1)):
        with pytest.raises(ValueError): module.collect(max_pages=n,interval=interval)
