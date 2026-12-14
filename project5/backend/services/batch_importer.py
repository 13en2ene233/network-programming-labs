"""Bounded MOHRSS ETL with atomically committed, resumable batch checkpoints."""
from sqlalchemy import select, insert, func
from backend.database import Session
from backend.models import (Source, CollectionRun, RawRequest, RawRecord, Job,
    QualityIssue, ImportRun, ImportCheckpoint, JobRevision, now)
from backend.services.mohrss import clean_records
from backend.services.quality import summarize
from backend.services.job_merge import merge_candidate
from backend.services.evidence import new_run_id
from backend.services.locking import exclusive_work
import time

def source_snapshot(db, source_id):
    from backend.services.importer import snapshot
    if db.get(Source, source_id).name == 'mohrss':
        return snapshot(db)
    return {'total_jobs': db.scalar(select(func.count()).select_from(Job).where(Job.source_id==source_id)),
            'test_data': True}

def import_batches(collection_run_id, resume_id=None, batch_size=1000, after_write=None, timing_callback=None, incremental=False):
    """after_write is a test-only fault hook; never exposed through HTTP."""
    if not 1 <= batch_size <= 2000:
        raise ValueError('每批须为1至2000条')
    with exclusive_work():
        with Session.begin() as db:
            collection = db.get(CollectionRun, collection_run_id)
            if not collection or collection.status not in ('completed','partial_failed','paused'):
                raise ValueError('请选择已完成或部分失败的采集批次')
            if collection.config.get('mode') == 'description_supplement':
                raise ValueError('描述补充批次须使用专用更新入口')
            source_id = collection.source_id
            source = db.get(Source, source_id)
            isolated = str(db.get_bind().url.database).startswith('joblens_stage3b1_test_')
            if source.name != 'mohrss' and not (source.name=='mohrss_test' and isolated and collection.config.get('test_data')):
                raise ValueError('非正式来源只能在独立Stage3B1测试库导入')
            if after_write and not isolated:
                raise ValueError('故障注入只能用于独立测试库')
            if resume_id:
                run = db.get(ImportRun, resume_id)
                checkpoint = db.get(ImportCheckpoint, resume_id)
                if not run or not checkpoint or run.collection_run_id != collection_run_id:
                    raise ValueError('恢复批次不匹配')
                if run.status == 'completed':
                    return {c.name:getattr(run,c.name) for c in run.__table__.columns}
                run.status='running';run.error=None;run.ended_at=None
            else:
                before=source_snapshot(db,source_id)
                run=ImportRun(id=new_run_id(),collection_run_id=collection_run_id,status='running',
                    before_job_count=before['total_jobs'],before_stats=before,quality_summary={})
                db.add(run);db.flush()
                upper=db.scalar(select(func.max(RawRecord.id)).join(RawRequest).where(
                    RawRequest.collection_run_id==collection_run_id,RawRequest.success==True)) or 0
                previous=0
                if incremental:
                    previous=db.scalar(select(func.max(ImportCheckpoint.upper_raw_id)).join(ImportRun).where(
                        ImportRun.collection_run_id==collection_run_id,ImportRun.status=='completed')) or 0
                checkpoint=ImportCheckpoint(import_run_id=run.id,last_raw_id=previous,upper_raw_id=upper,batch_size=batch_size,committed_batches=0)
                db.add(checkpoint)
            run_id=run.id
        try:
            while True:
                batch_started=time.perf_counter()
                with Session.begin() as db:
                    checkpoint=db.get(ImportCheckpoint,run_id)
                    rows=db.execute(select(RawRecord.id,RawRecord.raw_json).join(RawRequest).where(
                        RawRequest.collection_run_id==collection_run_id,RawRequest.success==True,
                        RawRecord.id>checkpoint.last_raw_id,RawRecord.id<=checkpoint.upper_raw_id
                    ).order_by(RawRecord.id).limit(checkpoint.batch_size)).all()
                    run=db.get(ImportRun,run_id)
                    if not rows:
                        run.after_stats=source_snapshot(db,source_id);run.after_job_count=run.after_stats['total_jobs']
                        run.status='completed';run.ended_at=now()
                        return {c.name:getattr(run,c.name) for c in run.__table__.columns}
                    # Deterministic collection-wide first observation, independent of
                    # batch boundaries. Duplicate evidence stays in raw_records.
                    ids=[str(r[1].get('acb200','')).strip() for r in rows if r[1].get('acb200') is not None]
                    canonical=dict(db.execute(select(RawRecord.source_job_id,func.min(RawRecord.id)).join(RawRequest).where(
                        RawRequest.collection_run_id==collection_run_id,RawRequest.success==True,
                        RawRecord.id<=checkpoint.upper_raw_id,RawRecord.source_job_id.in_(ids)
                    ).group_by(RawRecord.source_job_id)).all())
                    selected=[];duplicate_issues=[]
                    for rid,raw in rows:
                        jid=str(raw.get('acb200','')).strip() if raw.get('acb200') is not None else ''
                        if jid and canonical.get(jid,rid)!=rid:
                            duplicate_issues.append(dict(raw_record_id=rid,field_name='source_job_id',issue_type='duplicate',
                                original_value=jid,cleaned_value=None,action='skip_duplicate',severity='warning'))
                        else: selected.append((rid,raw))
                    etl_started=time.perf_counter()
                    cleaned,issues=clean_records(selected)
                    etl_seconds=time.perf_counter()-etl_started
                    issues.extend(duplicate_issues)
                    existing={j.source_job_id:j for j in db.scalars(select(Job).where(
                        Job.source_id==source_id,Job.source_job_id.in_([r['source_job_id'] for r in cleaned])).with_for_update())}
                    new=[];inserted=updated=skipped=0
                    for candidate in cleaned:
                        prior=existing.get(candidate['source_job_id'])
                        data,changed,digest=merge_candidate(candidate,prior)
                        if prior and not changed:
                            skipped+=1
                            continue
                        data.update(source_id=source_id,content_hash=digest)
                        if prior:
                            db.add(JobRevision(job_id=prior.id,import_run_id=run_id,
                                before_raw_record_id=prior.raw_record_id,after_raw_record_id=data['raw_record_id'],
                                before_description_raw_id=prior.description_raw_record_id,
                                after_description_raw_id=data.get('description_raw_record_id'),changed_fields=changed))
                            for key,value in data.items(): setattr(prior,key,value)
                            updated+=1
                        else:
                            new.append(data);inserted+=1
                    if new: db.execute(insert(Job),new)
                    # Only this batch's issue keys are loaded; repeat import does not multiply events.
                    known=set(db.execute(select(QualityIssue.raw_record_id,QualityIssue.field_name,QualityIssue.issue_type).where(
                        QualityIssue.raw_record_id.in_([r[0] for r in rows]))).all())
                    pending=[i for i in issues if (i['raw_record_id'],i['field_name'],i['issue_type']) not in known]
                    for start in range(0,len(pending),1000): db.execute(insert(QualityIssue),pending[start:start+1000])
                    quality=summarize(len(rows),cleaned,issues)
                    totals=dict(run.quality_summary or {})
                    for key,value in quality.items():
                        if key=='issue_counts':
                            counts=dict(totals.get(key,{}))
                            for kind,count in value.items(): counts[kind]=counts.get(kind,0)+count
                            totals[key]=counts
                        else: totals[key]=totals.get(key,0)+value
                    run.quality_summary=totals
                    run.inserted_count+=inserted;run.updated_count+=updated
                    run.skipped_count+=skipped+quality['duplicate_records'];run.rejected_count+=quality['rejected_records']
                    checkpoint.last_raw_id=rows[-1][0];checkpoint.committed_batches+=1
                    db.flush()
                    if after_write: after_write(db,checkpoint.committed_batches)
                    timing={'import_run_id':run_id,'batch':checkpoint.committed_batches,'raw_records':len(rows),'etl_seconds':etl_seconds}
                if timing_callback:
                    timing['transaction_wall_seconds']=time.perf_counter()-batch_started
                    timing['database_and_bookkeeping_seconds']=timing['transaction_wall_seconds']-etl_seconds
                    timing_callback(timing)
                # A process exit here can resume using the last committed raw ID.
        except Exception as exc:
            with Session.begin() as db:
                run=db.get(ImportRun,run_id);run.status='failed';run.ended_at=now()
                run.error='当前批已回滚，已提交批保留；可使用此导入ID恢复。'+type(exc).__name__
            raise
