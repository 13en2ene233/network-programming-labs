from contextlib import nullcontext
from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool
from backend.models import Base, Source, CollectionRun, RawRequest, RawRecord, Job, Skill, JobSkill, User, Favorite, now
from backend.database import get_db
from backend.routers import admin, jobs, auth

@pytest.fixture
def setup(monkeypatch):
    engine=create_engine('sqlite://',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db=Session(engine)
    db.add(Source(id=1,name='mohrss',base_url='http://test'))
    db.add(CollectionRun(id='r',source_id=1,config={}))
    db.add(RawRequest(id=1,collection_run_id='r',page=1,request_url='http://test',collected_at=now(),elapsed_ms=1,response_size=1,record_count=2,success=True,retry_count=0))
    db.add(RawRecord(id=1,raw_request_id=1,ordinal=1,raw_json={'original':True},content_hash='raw'))
    db.add_all([Job(id=1,source_id=1,source_job_id='a',title='Python开发',company='甲',region_name='杭州',raw_record_id=1,salary_valid=False,content_hash='a'),Job(id=2,source_id=1,source_job_id='b',title='Java开发',company='Python公司',region_name='上海',raw_record_id=1,salary_valid=False,content_hash='b')])
    db.add(Skill(id=1,name='Python'));db.add(User(id=1,username='tester',password_hash='test'))
    db.add(JobSkill(job_id=1,skill_id=1));db.add(Favorite(user_id=1,job_id=1));db.commit()
    app=FastAPI();app.include_router(admin.router);app.include_router(jobs.router)
    app.dependency_overrides[get_db]=lambda:db
    monkeypatch.setattr(admin,'exclusive_work',nullcontext,raising=False)
    yield TestClient(app),app,db
    db.close();engine.dispose()

def test_title_search(setup):
    client,app,db=setup
    result=client.get('/api/jobs',params={'title':'Python'}).json()
    assert result['total']==1
    assert result['items'][0]['id']==1
    assert client.get('/api/jobs',params={'title':'Python','region':'上海'}).json()['total']==0
    assert client.get('/api/jobs',params={'title':'%'}).json()['total']==0

def test_delete_permissions_and_evidence(setup):
    client,app,db=setup
    assert client.post('/api/admin/jobs/delete',json={'job_ids':[1]}).status_code==401
    app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=False)
    assert client.post('/api/admin/jobs/delete',json={'job_ids':[1]}).status_code==403
    app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=True)
    assert client.post('/api/admin/jobs/delete',json={'job_ids':[]}).status_code==422
    result=client.post('/api/admin/jobs/delete',json={'job_ids':[1,1,999]})
    assert result.status_code==200,result.text
    assert result.json()['deleted_count']==1
    assert db.scalar(select(func.count()).select_from(Job))==1
    assert db.scalar(select(func.count()).select_from(Favorite))==0
    assert db.scalar(select(func.count()).select_from(JobSkill))==0
    assert db.scalar(select(func.count()).select_from(RawRecord))==1
    assert db.scalar(select(func.count()).select_from(RawRequest))==1
    assert db.scalar(select(func.count()).select_from(Skill))==1
    assert client.post('/api/admin/jobs/delete',json={'job_ids':[1]}).json()['deleted_count']==0

def test_busy_delete_rejected(setup,monkeypatch):
    client,app,db=setup
    app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=True)
    def busy():raise RuntimeError('任务运行中')
    monkeypatch.setattr(admin,'exclusive_work',busy,raising=False)
    assert client.post('/api/admin/jobs/delete',json={'job_ids':[1]}).status_code==409
    assert db.scalar(select(func.count()).select_from(Job))==2

def test_batch_delete(setup):
    client,app,db=setup
    app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=True)
    assert client.post('/api/admin/jobs/delete',json={'job_ids':[1,2]}).json()['deleted_count']==2
    assert client.get('/api/jobs').json()['total']==0
    assert db.get(RawRecord,1).raw_json=={'original':True}

def test_delete_rolls_back(setup,monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    client,app,db=setup
    app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=True)
    original=db.execute
    def fail(statement,*args,**kwargs):
        if getattr(statement,'is_delete',False) and statement.table.name=='jobs':
            raise SQLAlchemyError('simulated write failure')
        return original(statement,*args,**kwargs)
    monkeypatch.setattr(db,'execute',fail)
    with pytest.raises(SQLAlchemyError):
        client.post('/api/admin/jobs/delete',json={'job_ids':[1]})
    assert db.scalar(select(func.count()).select_from(Job))==2
    assert db.scalar(select(func.count()).select_from(Favorite))==1
    assert db.scalar(select(func.count()).select_from(JobSkill))==1
