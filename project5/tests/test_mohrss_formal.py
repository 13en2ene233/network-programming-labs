import json,hashlib
from contextlib import nullcontext
from pathlib import Path
import pytest,httpx
from tests.test_mohrss_stage2 import collector


def test_description_quarantine_and_etl(monkeypatch):
    from backend.services import description_gate as gate
    from backend.services.mohrss import clean_records
    monkeypatch.setattr(gate,'unsafe',lambda value:value=='RISK')
    rows=gate.isolate_descriptions([{'acb200':'1','aca112':'岗位','aab004':'公司','acb22a':'RISK'},
        {'acb200':'2','aca112':'岗位','acb22a':'3年经验，工资5000元，工作时间9:00-18:00'}])
    assert rows[0]['acb22a'] is None and rows[0]['_privacy_withheld']
    cleaned,issues=clean_records(list(enumerate(rows,1)))
    assert len(cleaned)==2 and cleaned[0]['description_status']=='pending_review'
    assert cleaned[0]['description'] is None and '5000' in cleaned[1]['description']
    assert any(x['issue_type']=='privacy_pending_review' for x in issues)
    with pytest.raises(ValueError):gate.isolate_descriptions([{'aca112':'RISK'}])


def test_snapshot_admission_keeps_old_failure_and_is_idempotent(collector,tmp_path,monkeypatch):
    from backend.models import CollectionRun,RawRequest,RawRecord,Job
    from backend.services.mohrss_review import admit_safe_snapshot
    from backend.services import batch_importer as importer
    from backend.config import ROOT
    from sqlalchemy import select,func
    from datetime import datetime
    _,factory=collector
    target=tmp_path/'snapshot.safe.json'
    rows=[dict(acb200=1000+i,aca112='示例岗位',aab004='示例公司',acb241=3500) for i in range(20)]
    rows[0]['_privacy_withheld']=True
    target.write_text(json.dumps(rows),encoding='utf-8')
    target.with_suffix('.meta.json').write_text(json.dumps(dict(http_status=200,
        failure_reason='privacy_review_stop',metadata={'pageNo':292})),encoding='utf-8')
    digest=hashlib.sha256(target.read_bytes()).hexdigest()
    with factory.begin() as db:
        db.add(CollectionRun(id='review',source_id=1,status='partial_failed',error='privacy_review_stop',raw_record_count=0,config={'blocked':True}))
        db.flush()
        old=RawRequest(collection_run_id='review',page=292,request_url='historical',collected_at=datetime.now(),http_status=200,elapsed_ms=1,response_size=1,record_count=20,
            success=False,failure_reason='privacy_review_stop',retry_count=0,raw_file_path=str(target),artifact_hash=digest)
        db.add(old);db.flush();oldid=old.id
        receipt=admit_safe_snapshot(db,old.id,'用户明确允许保留安全基础字段，风险描述待核查')
        assert admit_safe_snapshot(db,old.id,'重复审核')==receipt
        assert not old.success and old.failure_reason=='privacy_review_stop'
        assert receipt['network_requested'] is False and receipt['privacy_pending_count']==1
    monkeypatch.setattr(importer,'Session',factory);monkeypatch.setattr(importer,'exclusive_work',nullcontext)
    first=importer.import_batches('review');second=importer.import_batches('review')
    assert first['inserted_count']==20 and second['inserted_count']==second['updated_count']==0
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Job))==20
        risky=db.scalar(select(Job).where(Job.source_job_id=='1000'))
        assert risky.description is None and risky.description_status=='pending_review'
        assert db.scalar(select(func.count()).select_from(RawRecord))==20
        assert not db.get(RawRequest,oldid).success
    assert hashlib.sha256(target.read_bytes()).hexdigest()==digest


def test_pause_avoids_network(collector,monkeypatch):
    from backend.models import CollectionRun
    from backend.services import mohrss_unique_collector as module
    _,factory=collector
    monkeypatch.setattr(module,'Session',factory);monkeypatch.setattr(module,'exclusive_work',nullcontext)
    with factory.begin() as db:db.add(CollectionRun(id='pause',source_id=1,status='paused',config={'mode':'mohrss_unique_campaign','unique_target':10000,'max_new_pages':5,'observed_total_pages':500,'pause_requested':True}))
    def forbidden(_):raise AssertionError('paused task requested network')
    result=module.collect_segment('pause',transport=httpx.MockTransport(forbidden))
    assert result['collected_pages']==0 and result['pause_reason']=='operator_paused'


def test_stage_confirmation_cannot_skip_or_start_before_goal(collector,monkeypatch,tmp_path):
    from backend.models import CollectionRun
    from backend.services import mohrss_admin as module
    _,factory=collector
    path=tmp_path/'permit.json';path.write_text(json.dumps({'campaign_run_id':'phase','unique_target':10000}),encoding='utf-8')
    monkeypatch.setattr(module,'PATH',path)
    with factory.begin() as db:
        db.add(CollectionRun(id='phase',source_id=1,status='paused',config={'unique_target':10000}));db.flush()
        with pytest.raises(ValueError):module.confirm_next(db,30000,'确认推进到30000个唯一真实岗位','test')
        monkeypatch.setattr(module,'status',lambda db:{'stage_reached':True,'next_target':30000,'database_unique_jobs':10000})
        with pytest.raises(ValueError):module.confirm_next(db,100000,'确认推进到100000个唯一真实岗位','test')
        approval=module.confirm_next(db,30000,'确认推进到30000个唯一真实岗位','test')
        assert approval['target']==30000 and not json.loads(path.read_text(encoding='utf-8'))['active']


def test_pending_review_preserves_known_safe_description():
    from types import SimpleNamespace
    from backend.services.job_merge import merge_candidate
    candidate=dict(description=None,description_source='list',description_status='pending_review',description_raw_record_id=None)
    prior=SimpleNamespace(description='已核验的安全职责',description_source='list',description_status='complete',description_raw_record_id=1)
    data,_,_=merge_candidate(candidate,prior)
    assert data['description']==prior.description and data['description_status']=='complete'
    prior=SimpleNamespace(description=None,description_source=None,description_status=None,description_raw_record_id=None)
    data,changed,_=merge_candidate(candidate,prior)
    assert data['description'] is None and data['description_status']=='pending_review'
    assert 'description_status' in changed


def test_unsafe_basic_fields_discard_entire_parsed_payload(monkeypatch):
    from backend.services import mohrss_fetch as fetch,description_gate as gate
    monkeypatch.setattr(fetch,'parse',lambda body:([{'aca112':'RISK','acb200':'1'}],{'pageNo':'1','totalpages':'3','totalcount':'60'}))
    monkeypatch.setattr(gate,'unsafe',lambda value:value=='RISK')
    rows,result=fetch.fetch_page(1,httpx.MockTransport(lambda r:httpx.Response(200,text='offline test')))
    assert rows==[] and result['failure_reason']=='parse_failure'


def test_stage_target_stops_without_network_or_next_stage(collector,monkeypatch,tmp_path):
    from backend.models import CollectionRun
    from backend.services import mohrss_admin as module
    _,factory=collector
    monkeypatch.setattr(module,'Session',factory);monkeypatch.setattr(module,'OUT',tmp_path/'runs')
    path=tmp_path/'permission.json';path.write_text(json.dumps({'active':True,'unique_target':10000}),encoding='utf-8');monkeypatch.setattr(module,'PATH',path)
    with factory.begin() as db:db.add(CollectionRun(id='done',source_id=1,status='paused',config={'unique_target':10000,'network_enabled':True}))
    monkeypatch.setattr(module,'progress',lambda db,run_id:{'database_unique_jobs':10000,'stage_target':10000})
    def no_network(*a,**k):raise AssertionError('target reached but collector called')
    monkeypatch.setattr(module,'collect_segment',no_network)
    monkeypatch.setattr(module,'import_batches',lambda *a,**k:{'inserted_count':0,'updated_count':0})
    module.execute('done')
    with factory() as db:
        run=db.get(CollectionRun,'done')
        assert run.status=='paused' and run.config['stage_stop_reason']=='unique_target_reached'
        assert run.config['unique_target']==10000 and not run.config['network_enabled']
    assert json.loads(path.read_text(encoding='utf-8'))['active'] is False


def test_restriction_headers_win_over_interrupted_body():
    from backend.services.mohrss_fetch import fetch_page
    class Broken(httpx.SyncByteStream):
        def __iter__(self):
            yield b'partial'
            raise httpx.RemoteProtocolError('offline interrupted body')
    for code in (401,403,429):
        rows,result=fetch_page(1,httpx.MockTransport(lambda request:httpx.Response(code,stream=Broken())))
        assert result['failure_reason']=='access_restriction_stop' and result['http_status']==code and not rows
