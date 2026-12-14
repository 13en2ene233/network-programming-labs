import pytest
from backend.services.descriptions import clean_description
from tests.test_mohrss_stage2 import collector, page

@pytest.mark.parametrize('text',[
    '联系人：王老师：1234567890',
    '[联系信息已移除]：1234567890',
    '联系电话 123 456 7890',
    '电话：123-456-7890',
    '联系人：王老师\n1234567890',
    '联系号码：123.456.7890',
])
def test_contextual_nonstandard_contact(text):
    result=clean_description(text+'；工资3000-5000元，年龄18-35岁，2年经验，9:00-18:00上班')['text']
    assert '123' not in result and '王老师' not in result
    for value in ('3000-5000元','18-35岁','2年经验','9:00-18:00'): assert value in result
    assert clean_description(result)['text']==result

def test_unlabelled_normal_numbers_preserved():
    text='工资3000-5000元，年龄18-35岁，2年以上，9:00-18:00，月产量1234567890件，电话销售岗位'
    assert clean_description(text)['text']==text

def test_guard_withholds_old_raw_and_job_fields():
    from backend.services.privacy import display_guard
    value={'description':'联系人：李老师：1234567890','raw_json':{'acb22a':'[联系信息已移除]：1234567890'},'salary_min':3000}
    assert display_guard(value)=={'description':None,'raw_json':{'acb22a':None},'salary_min':3000}
    assert value['description'] is not None # never mutate evidence

def test_privacy_shortening_can_update_verified_description():
    from types import SimpleNamespace
    from backend.services.job_merge import merge_candidate
    old='工作认真；[联系信息已移除]：1234567890'
    prior=SimpleNamespace(description=old,description_status='complete',description_source='list',description_raw_record_id=1)
    candidate={'description':clean_description(old)['text'],'description_status':'unverified','description_source':'list','description_raw_record_id':1}
    merged,changed,_=merge_candidate(candidate,prior)
    assert merged['description']==clean_description(old)['text'] and merged['description_status']=='complete'
    assert 'description' in changed

def test_versioned_raw_and_file_access(collector,tmp_path,monkeypatch):
    import json,hashlib
    from datetime import datetime
    from backend.models import CollectionRun,RawRequest,RawRecord,RawRedaction,ArtifactRedaction
    from backend.services.mohrss_adapter import digest
    from backend.services.trace import row_dict
    from backend.routers import trace
    from fastapi import HTTPException
    _,factory=collector;monkeypatch.setattr(trace,'RAW_DIR',tmp_path)
    old={'acb200':'123','acb22a':'电话：1234567890'}
    new={**old,'acb22a':clean_description(old['acb22a'])['text']}
    old_path=tmp_path/'old.json';new_path=tmp_path/'new.json'
    old_path.write_text(json.dumps([old]),encoding='utf-8');new_path.write_text(json.dumps([new]),encoding='utf-8')
    old_hash=hashlib.sha256(old_path.read_bytes()).hexdigest();new_hash=hashlib.sha256(new_path.read_bytes()).hexdigest()
    with factory.begin() as db:
        db.add(CollectionRun(id='privacy-test',source_id=1,config={}));db.flush()
        req=RawRequest(collection_run_id='privacy-test',page=1,request_url='offline',collected_at=datetime.now(),elapsed_ms=1,response_size=1,record_count=1,success=True,retry_count=0,raw_file_path=str(old_path),artifact_hash=old_hash)
        db.add(req);db.flush()
        raw=RawRecord(raw_request_id=req.id,ordinal=1,source_job_id='123',raw_json=old,content_hash=digest(old));db.add(raw);db.flush()
        assert row_dict(raw)['raw_json']['acb22a'] is None
        assert row_dict(raw)['privacy_display']=='withheld_pending_review'
        with pytest.raises(HTTPException) as withheld:trace.request_file(req.id,db)
        assert withheld.value.status_code==403
        db.add(RawRedaction(raw_record_id=raw.id,cleaning_version='description-v2',original_hash=digest(old),revised_hash=digest(new),safe_json=new))
        db.add(ArtifactRedaction(raw_request_id=req.id,original_path=str(old_path),revised_path=str(new_path),quarantine_path='not-served',original_hash=old_hash,revised_hash=new_hash,cleaning_version='description-v2'));db.flush()
        assert raw.raw_json==old and raw.content_hash==digest(old)
        assert row_dict(raw)['raw_json']==new
        assert row_dict(req)['artifact_hash']==new_hash
        assert trace.request_file(req.id,db).body==new_path.read_bytes()
        new_path.write_text('tampered',encoding='utf-8')
        with pytest.raises(HTTPException) as error:trace.request_file(req.id,db)
        assert error.value.status_code==409

@pytest.mark.parametrize('failure',['close','timeout','body'])
def test_failed_page_preserved_and_offline_resume(collector,failure):
    import httpx
    from sqlalchemy import select,func
    from backend.models import CollectionRun,RawRequest,RawRecord
    module,factory=collector;calls=[]
    class BrokenBody(httpx.SyncByteStream):
        def __iter__(self):
            yield b'<input incomplete'
            raise httpx.RemoteProtocolError('mock incomplete response body')
    def handler(request):
        n=int(request.url.params['pageNo']);calls.append(n)
        if calls==[1,2]:
            if failure=='close': raise httpx.RemoteProtocolError('mock connection closed',request=request)
            if failure=='timeout': raise httpx.ReadTimeout('mock timeout',request=request)
            return httpx.Response(200,stream=BrokenBody())
        return httpx.Response(200,text=page([{'acb200':n,'aca112':'岗位'}]))
    transport=httpx.MockTransport(handler)
    rid=module.collect(max_pages=3,transport=transport)
    with factory() as db:
        run=db.get(CollectionRun,rid)
        assert run.success_pages==1 and run.config['next_page']==2
        assert db.scalar(select(func.count()).select_from(RawRecord))==1
        failed=db.scalar(select(RawRequest).where(RawRequest.page==2))
        assert not failed.success and failed.record_count==0
        import json
        from pathlib import Path
        diagnostic=json.loads(Path(failed.raw_file_path).with_suffix('.meta.json').read_text(encoding='utf-8'))['diagnostic']
        assert diagnostic['response_complete'] is False
        assert diagnostic['phase']==('read_body' if failure=='body' else 'connect_or_headers')
        if failure=='body': assert failed.http_status==200 and failed.response_size>0
    module.collect(rid,transport=transport)
    assert calls==[1,2,2,3]
    with factory() as db:
        assert db.get(CollectionRun,rid).status=='completed'
        assert db.scalar(select(func.count()).select_from(RawRecord))==3
        assert db.scalar(select(func.count()).select_from(RawRequest).where(RawRequest.page==1))==1
