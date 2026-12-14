from tests.test_mohrss_stage2 import collector

def test_progress_distinguishes_snapshots_positions_and_unique_ids(collector):
    from datetime import datetime,timedelta
    from backend.models import CollectionRun,RawRequest,RawRecord,Job
    from backend.services.mohrss_progress import progress
    _,factory=collector
    with factory.begin() as db:
        for i in (1,2):
            db.add(CollectionRun(id=str(i),source_id=1,started_at=datetime(2026,1,i),status='completed',config={}))
            db.flush()
            req=RawRequest(collection_run_id=str(i),page=1,request_url='offline',collected_at=datetime(2026,1,i),elapsed_ms=1,response_size=1,record_count=2,success=True,retry_count=0)
            db.add(req);db.flush()
            for ordinal,jid in enumerate(('a','b') if i==1 else ('b','c'),1):
                raw=RawRecord(raw_request_id=req.id,ordinal=ordinal,source_job_id=jid,raw_json={},content_hash='0'*64)
                db.add(raw);db.flush()
                if not (i==2 and jid=='b'):db.add(Job(source_id=1,source_job_id=jid,title='岗位',raw_record_id=raw.id,salary_valid=False,content_hash='0'*64))
        db.flush();p=progress(db,'2')
        assert p['successful_page_snapshots']==2 and p['successful_page_positions']==1
        assert p['cumulative_raw_records']==4 and p['batch_unique_ids']==2
        assert p['historical_duplicate_ids']==1 and p['database_unique_jobs']==3
        assert p['remaining_to_100000']==99997

def test_targets_never_auto_advance():
    from backend.services.mohrss_progress import should_pause
    assert not should_pause(9999,10000)
    assert should_pause(10000,10000)
    assert should_pause(100001,100000)
