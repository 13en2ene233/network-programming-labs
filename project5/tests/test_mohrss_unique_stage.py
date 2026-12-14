import json,html
import httpx
from contextlib import nullcontext
from tests.test_mohrss_stage2 import collector

def test_skip_success_and_pause_on_actual_unique_target(collector,monkeypatch,tmp_path):
    from sqlalchemy import insert,select,func
    from backend.models import CollectionRun,RawRequest,RawRecord,Job
    from backend.services import mohrss_unique_collector as module
    from datetime import datetime
    _,factory=collector
    monkeypatch.setattr(module,'Session',factory);monkeypatch.setattr(module,'exclusive_work',nullcontext)
    monkeypatch.setattr(module,'RAW_DIR',tmp_path/'unique');monkeypatch.setattr(module.time,'sleep',lambda _:None)
    with factory.begin() as db:
        db.add(CollectionRun(id='old',source_id=1,status='completed',config={}))
        db.add(CollectionRun(id='new',source_id=1,status='paused',config={'mode':'mohrss_unique_campaign','unique_target':10000,'max_new_pages':5,'observed_total_pages':500}))
        db.flush()
        req=RawRequest(collection_run_id='old',page=1,request_url='offline',collected_at=datetime.now(),elapsed_ms=1,response_size=1,record_count=1,success=True,retry_count=0)
        db.add(req);db.flush();raw=RawRecord(raw_request_id=req.id,ordinal=1,source_job_id='old',raw_json={'acb200':'old'},content_hash='0'*64);db.add(raw);db.flush()
        db.execute(insert(Job),[dict(source_id=1,source_job_id='old'+str(i),title='岗位',raw_record_id=raw.id,salary_valid=False,content_hash='0'*64) for i in range(9999)])
    calls=[]
    def handler(request):
        n=int(request.url.params['pageNo']);calls.append(n)
        values={'pageNo':str(n),'totalpages':'500','totalcount':'10000','findjoblist':json.dumps([{'acb200':'new','aca112':'岗位'}])}
        return httpx.Response(200,text=''.join(f'<input id="{k}" value="{html.escape(v)}">' for k,v in values.items()))
    result=module.collect_segment('new',transport=httpx.MockTransport(handler))
    assert calls==[2] and result['prospective_unique_jobs']==10000
    # Pending raw makes another segment stop too, even before ETL runs.
    result=module.collect_segment('new',transport=httpx.MockTransport(handler))
    assert calls==[2] and result['collected_pages']==0

def test_incremental_import_does_not_reprocess_committed_raw(collector,monkeypatch):
    from sqlalchemy import select
    from datetime import datetime
    from backend.models import CollectionRun,RawRequest,RawRecord,Job
    from backend.services import batch_importer as module
    from backend.services.mohrss_adapter import digest
    _,factory=collector
    monkeypatch.setattr(module,'Session',factory);monkeypatch.setattr(module,'exclusive_work',nullcontext)
    with factory.begin() as db:db.add(CollectionRun(id='incremental',source_id=1,status='paused',config={}))
    for n in (1,2):
        with factory.begin() as db:
            req=RawRequest(collection_run_id='incremental',page=n,request_url='offline',collected_at=datetime.now(),elapsed_ms=1,response_size=1,record_count=1,success=True,retry_count=0)
            db.add(req);db.flush();row={'acb200':str(n),'aca112':'岗位','acb22a':'职责'}
            db.add(RawRecord(raw_request_id=req.id,ordinal=1,source_job_id=str(n),raw_json=row,content_hash=digest(row)))
        result=module.import_batches('incremental',incremental=True)
        assert result['inserted_count']==1 and result['quality_summary']['raw_records']==1
    result=module.import_batches('incremental')
    assert result['inserted_count']==result['updated_count']==0 and result['skipped_count']==2

def test_manual_recovery_preserves_failure_and_rejects_restrictions(collector,monkeypatch,tmp_path):
    import pytest
    from datetime import datetime
    from backend.models import CollectionRun,RawRequest
    from backend.services import mohrss_campaign_scope as scope
    from backend.services.mohrss_recovery import prepare_manual_resume
    _,factory=collector
    path=tmp_path/'permission.json';path.write_text(json.dumps({'active':False,'campaign_run_id':'recover','unique_target':10000}),encoding='utf-8');monkeypatch.setattr(scope,'PATH',path)
    with factory.begin() as db:
        run=CollectionRun(id='recover',source_id=1,status='partial_failed',error='RemoteProtocolError',config={'blocked':True})
        db.add(run);db.flush()
        failed=RawRequest(collection_run_id=run.id,page=9,request_url='offline',collected_at=datetime.now(),elapsed_ms=5,response_size=0,record_count=0,success=False,failure_reason='RemoteProtocolError',retry_count=0)
        db.add(failed);db.flush()
        with pytest.raises(ValueError):prepare_manual_resume(db,run.id,failed.id,'')
        p,approval=prepare_manual_resume(db,run.id,failed.id,'人工确认仅恢复这次普通网络中断，不扩大目标')
        assert p['active'] and run.config['next_page']==9 and not run.config['blocked']
        assert failed.failure_reason=='RemoteProtocolError' and not failed.success
        for error in ('access_restriction_stop','repeated_page_stop','http_429'):
            run.error=error;failed.failure_reason=error
            with pytest.raises(ValueError):prepare_manual_resume(db,run.id,failed.id,'人工确认不能绕过明确的网站访问限制')


def test_execution_preserves_prior_evidence(tmp_path):
    from backend.services.mohrss_execution import begin_execution,write_execution,worker_identity,worker_is_alive
    prior={'stage-checkpoints.json':b'[{"old":true}]','stage-result.json':b'{"stop":"ReadTimeout"}','stage-idempotency.json':b'{"inserted":0}'}
    for name,value in prior.items():(tmp_path/name).write_bytes(value)
    execution_id,directory,results=begin_execution(tmp_path)
    assert results==[{'old':True}]
    for name,value in prior.items():assert (directory/('prior-'+name)).read_bytes()==value
    write_execution(directory,'result.json',{'execution':execution_id})
    import pytest
    with pytest.raises(FileExistsError):write_execution(directory,'result.json',{})
    assert worker_is_alive(worker_identity())


def test_manual_interruption_recovery_requires_dead_worker(collector,monkeypatch,tmp_path):
    import pytest
    from datetime import datetime
    from backend.models import CollectionRun,RawRequest
    from backend.services import mohrss_campaign_scope as scope,mohrss_recovery as recovery
    _,factory=collector
    path=tmp_path/'permission.json';path.write_text(json.dumps({'active':True,'campaign_run_id':'crash','unique_target':10000}),encoding='utf-8');monkeypatch.setattr(scope,'PATH',path)
    with factory.begin() as db:
        run=CollectionRun(id='crash',source_id=1,status='running',config={'worker_identity':{'pid':123,'created':456}})
        db.add(run);db.flush()
        failed=RawRequest(collection_run_id=run.id,page=9,request_url='offline',collected_at=datetime.now(),elapsed_ms=0,response_size=0,record_count=0,success=False,failure_reason='interrupted_before_commit',retry_count=0)
        db.add(failed);db.flush()
        monkeypatch.setattr(recovery,'worker_is_alive',lambda identity:True)
        with pytest.raises(ValueError):recovery.prepare_manual_resume(db,run.id,failed.id,'人工确认仅恢复进程中断后的未完成页面')
        monkeypatch.setattr(recovery,'worker_is_alive',lambda identity:False)
        permit,approval=recovery.prepare_manual_resume(db,run.id,failed.id,'人工确认仅恢复进程中断后的未完成页面')
        assert permit['active'] and run.config['next_page']==9
        assert not failed.success and failed.failure_reason=='interrupted_before_commit'
        assert approval['reason']=='interrupted_before_commit'
