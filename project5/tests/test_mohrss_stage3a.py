"""All generated responses stay in isolated SQLite; never call the real source."""
import json
import time
from pathlib import Path
import httpx
import pytest
from sqlalchemy import select,func
from test_mohrss_stage2 import collector,page
from backend.services.page_history import PageHistory
from backend.services.quality import summarize
from backend.models import CollectionRun,RawRecord,RawRequest,QualityIssue

def test_partial_overlap_not_replay():
    history=PageHistory();history.add(1,[{'acb200':n} for n in range(20)])
    metrics,reason=history.inspect([{'acb200':n} for n in range(19,39)])
    assert reason is None and metrics['cross_page_duplicate_ratio']==0.05
    metrics,reason=history.inspect([{'acb200':n} for n in reversed(range(20))])
    assert reason=='repeated_page_stop' and metrics['suspected_first_page_fallback']

def test_quality_scope_separated():
    issues=[dict(raw_record_id=1,issue_type=k,action='keep_null') for k in ('unconfirmed','missing_from_snapshot','unknown_code','invalid_format')]
    q=summarize(1,[{}],issues)
    assert q['quality_event_count']==2 and q['affected_records']==1
    assert q['source_limitation_events']==q['snapshot_omission_events']==1
    assert q['missing_records']==0 and q['total_event_count']==4

def test_live_network_disabled():
    from backend.services.mohrss_collector import collect
    with pytest.raises(ValueError,match='Stage 3A'): collect()

def test_only_confirmed_local_dictionary_and_no_invented_hierarchy():
    from backend.services.mohrss import clean_records,EDUCATION,JOB_TYPES
    assert EDUCATION == {'11':'博士研究生','14':'硕士研究生','21':'大学本科','31':'大学专科',
                         '41':'中等专科','44':'职业高中','47':'技工学校','61':'普通高中',
                         '71':'初中','81':'小学','90':'其他'}
    assert JOB_TYPES == {'1':'全职','2':'兼职','3':'实习','4':'临时','5':'小时工','6':'均可'}
    rows,issues=clean_records([(1,{'acb200':1,'aca112':'岗位','aac011':'00','acb239':'0',
        'aab302':'天河区','s_ctime':'2026-01-01','s_uptime':'2026-02-01','s_aae397':'2026-03-01','s_aae398':'2026-04-01','acb241':'3000元以上'})])
    row=rows[0]
    assert row['education'] is None and row['job_type'] is None
    assert row['province'] is None and row['city'] is None and row['district'] is None
    assert row['publish_date'] is None and row['salary_max'] is None and row['salary_min']==3000

def test_compact_run_does_not_send_all_page_metadata():
    from backend.routers.admin import compact_run
    row=CollectionRun(id='test',source_id=1,config={'pages':{str(n):{'data':'x'*50} for n in range(5000)},'sessions':[{'n':n} for n in range(20)]})
    result=compact_run(row)
    assert 'pages' not in result['config'] and len(result['config']['sessions'])==3
    assert len(row.config['pages'])==5000

def test_resume_page_157(collector):
    module,factory=collector;calls=[];interrupted=False
    def handler(request):
        nonlocal interrupted
        n=int(request.url.params['pageNo']);calls.append(n)
        if n==157 and not interrupted:
            interrupted=True;raise KeyboardInterrupt('offline interruption')
        return httpx.Response(200,text=page([{'acb200':n}]))
    transport=httpx.MockTransport(handler)
    with pytest.raises(KeyboardInterrupt): module.collect(max_pages=160,transport=transport)
    with factory() as db: rid=db.scalar(select(CollectionRun.id))
    module.collect(rid,transport=transport)
    assert calls==list(range(1,158))+list(range(157,161))
    with factory() as db:
        c=db.get(CollectionRun,rid).config['completeness']
        assert c['resumed_skipped_pages']==156 and c['unique_job_ids']==160 and c['failed_pages']==0
        assert db.get(CollectionRun,rid).config['simulation_only'] is True
        assert db.get(CollectionRun,rid).config['network_enabled'] is False

def test_5000_pages_100000_rows_offline(collector):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.database import get_db
    from backend.routers import admin,auth
    from types import SimpleNamespace
    module,factory=collector;calls=[];started=time.perf_counter()
    def handler(request):
        n=int(request.url.params['pageNo']);calls.append(n)
        return httpx.Response(200,text=page([{'acb200':20*(n-1)+i,'aca112':'OFFLINE TEST','aab004':'TEST'} for i in range(1,21)]))
    rid=module.collect(max_pages=5000,transport=httpx.MockTransport(handler))
    assert calls==list(range(1,5001))
    with factory() as db:
        run=db.get(CollectionRun,rid);counts=run.config['completeness']
        assert run.status=='completed' and counts['unique_job_ids']==100000 and counts['duplicate_ids']==0
        assert db.scalar(select(func.count()).select_from(RawRecord))==100000
        assert len(json.dumps(run.config))<5000
        # No all-log/all-raw payload: real admin handlers over the test database.
        app=FastAPI();app.include_router(admin.router)
        app.dependency_overrides[get_db]=lambda:db
        app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=True,username='demo-admin')
        # SQLite is opened from a TestClient thread; use per-request sessions.
        def dependency():
            with factory() as session: yield session
        app.dependency_overrides[get_db]=dependency
        with TestClient(app) as client:
            a=client.get('/api/admin/raw-records',params={'run_id':rid,'page':1000,'page_size':100}).json()
            assert a['total']==100000 and len(a['items'])==100
            b=client.get('/api/admin/requests',params={'run_id':rid,'page':250,'page_size':20}).json()
            assert b['total']==5000 and len(b['items'])==20
            assert client.get('/api/admin/raw-records',params={'run_id':rid,'page_size':100001}).status_code==422
    evidence={'mode':'offline MockTransport + isolated SQLite','network_requests':0,'pages':len(calls),'raw_records':100000,
              'elapsed_seconds':time.perf_counter()-started,'completeness':counts,'run_config_bytes':len(json.dumps(run.config)),
              'admin_raw_page_items':len(a['items']),'admin_request_page_items':len(b['items'])}
    import os
    out=Path(os.getenv('JOBLENS_TEST_EVIDENCE_DIR','logs/mohrss-stage3a'));out.mkdir(parents=True,exist_ok=True)
    (out/'offline-long-run.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')

def test_quality_pagination_and_types(collector):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from backend.database import get_db
    from backend.routers import admin,auth
    module,factory=collector
    rid=module.collect(max_pages=1,transport=httpx.MockTransport(lambda request:httpx.Response(200,text=page([{'acb200':1}]))))
    with factory.begin() as db:
        raw_id=db.scalar(select(RawRecord.id))
        for n in range(205):
            db.add(QualityIssue(raw_record_id=raw_id,field_name='test_'+str(n),issue_type='unconfirmed' if n%2 else 'unknown_code',action='keep_null',severity='warning'))
    app=FastAPI();app.include_router(admin.router)
    def dependency():
        with factory() as db: yield db
    app.dependency_overrides[get_db]=dependency
    app.dependency_overrides[auth.current_user]=lambda:SimpleNamespace(is_admin=True,username='demo-admin')
    with TestClient(app) as client:
        a=client.get('/api/admin/quality',params={'run_id':rid,'category':'unknown_code','page':2,'page_size':20}).json()
        assert a['total']==103 and len(a['items'])==20
        assert all(x['issue_type']=='unknown_code' for x in a['items'])
        q=client.get('/api/admin/quality-summary',params={'run_id':rid}).json()
        assert q['quality_event_count']==103 and q['affected_records']==1 and q['source_limitation_events']==102
        assert client.post('/api/admin/mohrss/collect').status_code==409
        assert client.post('/api/admin/mohrss/resume/'+rid).status_code==409
