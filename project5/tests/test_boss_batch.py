from contextlib import nullcontext
from types import SimpleNamespace
import threading
import pytest
from sqlalchemy import create_engine, select, func, BigInteger
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker


@pytest.fixture
def isolated(monkeypatch,tmp_path):
    from backend.models import Base
    from backend.services import boss_batch,boss_research
    @compiles(BigInteger,'sqlite')
    def identity(_type,_compiler,**kwargs): return 'INTEGER'
    engine=create_engine('sqlite+pysqlite:///:memory:')
    Base.metadata.create_all(engine)
    session=sessionmaker(engine,expire_on_commit=False)
    reader=SimpleNamespace(resolve_city=lambda value:(value,value),
        build_search_url=lambda keyword,city,page,filters:f'https://www.zhipin.com/web/geek/job?page={page}')
    monkeypatch.setattr(boss_research,'_vendor',lambda:reader)
    monkeypatch.setattr(boss_research,'Session',session)
    monkeypatch.setattr(boss_research,'RAW_DIR',tmp_path)
    monkeypatch.setattr(boss_batch,'Session',session)
    monkeypatch.setattr(boss_batch,'exclusive_work',nullcontext)
    yield boss_batch,session
    engine.dispose()


def test_four_searches_share_gate_and_persist_idempotently(isolated):
    batch,session=isolated
    from backend.models import Job,CollectionRun,RawRequest,RawRecord,ImportRun
    barrier=threading.Barrier(4)
    gates=[]
    def stream(reader,keyword,city,pages,port,stop,shared_gate):
        gates.append(id(shared_gate)); barrier.wait(2)
        job_id='shared0001' if keyword in ('Java','sales') else 'job000'+keyword
        yield 1,{'code':0,'zpData':{'jobList':[{'encryptJobId':job_id,'jobName':'test job',
            'brandName':'company','cityName':'杭州','salaryDesc':'10-15K'}]}},.1
    searches=[{'keyword':keyword,'city':str(index),'max_pages':1} for index,keyword in enumerate(('Java','sales','Python','support'))]
    for _ in range(2):
        batch_id=batch.collect_batch(searches,4,stream=stream)
        with session() as db:
            runs=list(db.scalars(select(CollectionRun).where(CollectionRun.config['batch_id'].as_string()==batch_id)))
            assert len(runs)==4
            assert all(r.status=='completed' and r.success_pages==1 for r in runs)
            from backend.routers.admin import boss_research_status
            status=boss_research_status(db)
            assert status['batch_id']==batch_id
            assert len(status['batch_runs'])==4
            assert status['jobs']==3
            assert db.scalar(select(func.count()).select_from(Job))==3
            for run in runs:
                req=db.scalar(select(RawRequest).where(RawRequest.collection_run_id==run.id))
                assert req.artifact_hash and req.success
                assert db.scalar(select(RawRecord).where(RawRecord.raw_request_id==req.id))
                imp=db.get(ImportRun,run.config['import_run_id'])
                if _: assert imp.inserted_count==0 and imp.skipped_count==1
        assert len(set(gates[-4:]))==1


def test_access_restriction_stops_other_searches_and_finalizes_runs(isolated):
    batch,session=isolated
    from backend.models import CollectionRun,RawRequest
    from backend.services.boss_adapter import BossResponseError
    barrier=threading.Barrier(4)
    def stream(reader,keyword,city,pages,port,stop,shared_gate):
        barrier.wait(2)
        if keyword=='Java': raise BossResponseError('access_restriction_stop')
        stop.wait(2)
        return
        yield
    batch.collect_batch([{'keyword':k,'city':'杭州'} for k in ('Java','sales','Python','support')],4,stream=stream)
    with session() as db:
        runs=list(db.scalars(select(CollectionRun)))
        assert all(r.status=='partial_failed' for r in runs)
        assert any(r.error=='access_restriction_stop' for r in runs)
        assert db.scalar(select(RawRequest).where(RawRequest.failure_reason=='access_restriction_stop'))


def test_resume_timeout_keeps_run_and_success_evidence(isolated):
    batch,session=isolated
    from backend.models import CollectionRun,RawRequest,Job
    from backend.services.boss_adapter import BossResponseError
    def payload(identity):
        return {'code':0,'zpData':{'jobList':[{'encryptJobId':identity,'jobName':'岗位','brandName':'公司'}]}}
    def failed_stream(*args,**kwargs):
        yield 1,payload('resume0001'),.1
        raise BossResponseError('list_response_not_captured')
    searches=[{'keyword':'Java','city':'杭州','max_pages':2}]
    bid=batch.collect_batch(searches,1,stream=failed_stream,campaign_id='campaign')
    with session() as db:
        run=db.scalar(select(CollectionRun));original=run.id
        request=db.scalar(select(RawRequest).where(RawRequest.success==True));hash_before=request.artifact_hash
    def resumed_stream(*args,**kwargs):
        assert kwargs['start_page']==2
        assert kwargs['previous_ids']=={1:['resume0001']}
        yield 2,payload('resume0002'),.1
    assert batch.collect_batch(searches,1,stream=resumed_stream,campaign_id='campaign',resume_batch=bid)==bid
    with session() as db:
        run=db.get(CollectionRun,original)
        assert run.status=='completed' and run.success_pages==2
        assert run.config['recovery_history'][0]['error']=='list_response_not_captured'
        assert db.scalar(select(func.count()).select_from(CollectionRun))==1
        assert db.scalar(select(func.count()).select_from(Job))==2
        assert db.scalar(select(RawRequest).where(RawRequest.success==True,RawRequest.page==1)).artifact_hash==hash_before
        assert db.scalar(select(RawRequest).where(RawRequest.success==False)).failure_reason=='list_response_not_captured'


def test_api_bounds_and_dispatch_without_network(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.routers import admin
    from backend.routers.auth import require_admin
    calls=[]
    app.dependency_overrides[require_admin]=lambda:object()
    monkeypatch.setattr(admin,'start',lambda action,fn,*args:calls.append(args) or {'accepted':True})
    try:
        client=TestClient(app)
        searches=[{'keyword':str(i),'city':'杭州','max_pages':1} for i in range(4)]
        assert client.post('/api/admin/boss/batch',json={'searches':searches,'workers':4}).status_code==202
        assert calls[-1]==(searches,4)
        assert client.post('/api/admin/boss/batch',json={'searches':searches,'workers':5}).status_code==422
        assert client.post('/api/admin/boss/batch',json={'searches':searches+[searches[0]]}).status_code==422
        assert client.post('/api/admin/boss/batch',json={'searches':[]}).status_code==422
    finally: app.dependency_overrides.clear()


def test_write_failure_preserves_failed_page_and_stops_group(isolated,monkeypatch):
    batch,session=isolated
    from backend.services import boss_research
    from backend.models import CollectionRun,RawRequest
    def stream(reader,keyword,city,pages,port,stop,shared_gate):
        yield 1,{},.1
    monkeypatch.setattr(boss_research,'_save_page',lambda *args:(_ for _ in ()).throw(RuntimeError('database write failed')))
    batch.collect_batch([{'keyword':k,'city':'杭州'} for k in ('Java','sales')],2,stream=stream)
    with session() as db:
        assert all(r.status=='partial_failed' for r in db.scalars(select(CollectionRun)))
        assert db.scalar(select(RawRequest).where(RawRequest.failure_reason=='RuntimeError'))


def test_restart_reconciliation_uses_latest_batch_and_preserves_evidence(isolated,monkeypatch,tmp_path):
    from backend.services import boss_campaign as campaign
    from backend.models import CollectionRun,RawRequest
    from backend.services.boss_adapter import BossResponseError
    batch,session=isolated
    monkeypatch.setattr(campaign,'Session',session)
    monkeypatch.setattr(campaign,'exclusive_work',nullcontext)
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'campaign.json')
    monkeypatch.setattr(campaign,'PAUSE_PATH',tmp_path/'campaign.pause')
    group=[{'keyword':'Java','city':'杭州','max_pages':2}]
    monkeypatch.setattr(campaign,'plan',lambda:group)
    def stream(*args,**kwargs):
        yield 1,{'code':0,'zpData':{'jobList':[{'encryptJobId':'restart0001','jobName':'岗位'}]}},.1
        raise BossResponseError('list_response_not_captured')
    bid=batch.collect_batch(group,1,stream=stream,campaign_id='restart-campaign')
    with session.begin() as db:
        run=db.scalar(select(CollectionRun))
        run.status='failed';run.error=campaign.RESTART_ERROR
    campaign.save({'id':'restart-campaign','status':'running','next_search':0,
        'last_batch_id':'stale-previous-batch','current_searches':group})
    assert campaign.reconcile_interrupted_campaign()
    state=campaign.read_state()
    assert state['status']=='stopped' and state['reason']=='process_restart'
    assert state['last_batch_id']==bid
    assert state['restart_history'][0]['old_last_batch_id']=='stale-previous-batch'
    campaign.validate_recovery()
    with session() as db:
        run=db.scalar(select(CollectionRun))
        assert run.status=='failed' and run.error==campaign.RESTART_ERROR
        assert db.scalar(select(func.count()).select_from(RawRequest))==2
    state['status']='running';campaign.save(state)
    with session.begin() as db:
        failed=db.scalar(select(RawRequest).where(RawRequest.success==False))
        failed.failure_reason='access_restriction_stop'
    with pytest.raises(ValueError,match='历史存在访问或分页限制'):
        campaign.reconcile_interrupted_campaign()
    assert campaign.read_state()['status']=='running'
