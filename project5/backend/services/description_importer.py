"""Update existing jobs only; preserve base-field provenance and old snapshots."""
from sqlalchemy import select
from backend.database import Session
from backend.models import Job,RawRecord,RawRequest,CollectionRun,ImportRun,now
from backend.services.descriptions import clean_description
from backend.services.locking import exclusive_work
from backend.services.evidence import new_run_id
from backend.services.importer import snapshot,serialize_run

def apply_description(job,raw):
    """A supplement never clears a description or changes unrelated job fields."""
    text=clean_description(raw.raw_json.get('acb22a'))['text']
    if not text: return False
    meta=raw.raw_json.get('_description') or {}
    status=meta.get('status') if meta.get('status') in ('complete','partial','unverified') else 'unverified'
    values={'description':text,'description_source':'list','description_status':status,'description_raw_record_id':raw.id}
    if all(getattr(job,k)==v for k,v in values.items()): return False
    for k,v in values.items(): setattr(job,k,v)
    return True

def import_descriptions(run_id):
    with exclusive_work():
        with Session.begin() as db:
            run=db.get(CollectionRun,run_id)
            if not run or run.config.get('mode')!='description_supplement': raise ValueError('Not a description supplement')
            before=snapshot(db)
            imported=ImportRun(id=new_run_id(),collection_run_id=run_id,status='running',before_job_count=before['total_jobs'],before_stats=before)
            db.add(imported)
            records=list(db.scalars(select(RawRecord).join(RawRequest).where(RawRequest.collection_run_id==run_id)))
            updated=matched=0
            for raw in records:
                job=db.scalar(select(Job).where(Job.source_id==run.source_id,Job.source_job_id==raw.source_job_id).with_for_update())
                if job is None: continue
                matched+=1
                updated+=int(apply_description(job,raw))
            db.flush()
            imported.inserted_count=0;imported.updated_count=updated;imported.skipped_count=len(records)-updated;imported.rejected_count=0
            imported.after_stats=snapshot(db);imported.after_job_count=imported.after_stats['total_jobs']
            imported.quality_summary={'raw_records':len(records),'matched_jobs':matched,'unmatched_records':len(records)-matched,
                'updated_descriptions':updated,'note':'只补充已存在岗位描述；不新增岗位，不变更基础字段'}
            imported.status='completed';imported.ended_at=now()
            assert imported.after_job_count==imported.before_job_count
            return serialize_run(imported)
