import json,hashlib
from types import SimpleNamespace as NS
from backend.services.mohrss_empty_recovery import eligible
from tests.test_mohrss_stage2 import collector

def test_only_one_verified_empty_response(tmp_path):
    path=tmp_path/'page.safe.json';path.write_bytes(b'[]')
    meta={'response_hash':'response','failure_reason':'pagination_metadata_mismatch','http_status':200,'diagnostic':{'response_complete':True},'metadata':{'pageNo':'939','pagecount':'0','totalcount':'0','totalpages':'0'}}
    def save():path.with_suffix('.meta.json').write_text(json.dumps(meta),encoding='utf-8')
    save()
    req=NS(id=1,success=False,http_status=200,record_count=0,failure_reason='pagination_metadata_mismatch',page=939,raw_file_path=str(path),artifact_hash=hashlib.sha256(b'[]').hexdigest(),response_hash='response')
    run=NS(id='run',error=req.failure_reason,config={'next_page':939})
    def check(count=1):
        values=iter([req,0,count]);return eligible(NS(scalar=lambda _:next(values)),run)
    assert check()
    assert not check(2)
    run.config['admin_confirmations']=[{'empty_recovery_page':939}]
    assert not check()
    run.config.pop('admin_confirmations')
    meta['metadata']['pageNo']='1';save();assert not check()
    meta['metadata']['pageNo']='939';meta['diagnostic']['response_complete']=False;save();assert not check()
    meta['diagnostic']['response_complete']=True;save()
    req.http_status=429;assert not check()
    req.http_status=200;path.write_bytes(b'[{}]');assert not check()


def test_concurrent_cancelled_followers_do_not_hide_verified_empty_page(collector,tmp_path):
    from datetime import datetime
    from backend.models import CollectionRun,RawRequest

    _,factory=collector
    path=tmp_path/'page_00939.safe.json';path.write_bytes(b'[]')
    meta={'response_hash':'response','failure_reason':'pagination_metadata_mismatch',
        'http_status':200,'diagnostic':{'response_complete':True},
        'metadata':{'pageNo':'939','pagecount':'0','totalcount':'0','totalpages':'0'}}
    path.with_suffix('.meta.json').write_text(json.dumps(meta),encoding='utf-8')
    with factory.begin() as db:
        run=CollectionRun(id='empty-batch',source_id=1,status='partial_failed',
            error='pagination_metadata_mismatch',config={'blocked':True,'next_page':939})
        db.add(run);db.flush()
        db.add(RawRequest(collection_run_id=run.id,page=939,request_url='offline',
            collected_at=datetime.now(),http_status=200,elapsed_ms=1,response_size=1,
            response_hash='response',record_count=0,success=False,retry_count=0,
            failure_reason=run.error,raw_file_path=str(path),artifact_hash=hashlib.sha256(b'[]').hexdigest()))
        db.flush()
        db.add(RawRequest(collection_run_id=run.id,page=940,request_url='offline',
            collected_at=datetime.now(),elapsed_ms=0,response_size=0,
            record_count=0,success=False,retry_count=0,
            failure_reason='stopped_after_prior_anomaly'))
    with factory() as db:
        assert eligible(db,db.get(CollectionRun,'empty-batch'))
    with factory.begin() as db:
        follower=db.query(RawRequest).filter_by(collection_run_id='empty-batch',page=940).one()
        follower.http_status=429
    with factory() as db:
        assert not eligible(db,db.get(CollectionRun,'empty-batch'))
