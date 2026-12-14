"""Public import entry point and shared statistics for MOHRSS import runs."""
from sqlalchemy import select, func
from backend.models import Job, JobSkill


def snapshot(db):
    from backend.services.statistics import summary
    from backend.schemas.filters import JobFilters
    result=summary(db,JobFilters())
    result.pop('evidence')
    from backend.services.queries import active_job
    result['job_skills']=db.scalar(select(func.count()).select_from(JobSkill).join(Job).where(active_job()))
    return result



def serialize_run(run):
    return {c.name: getattr(run,c.name) for c in run.__table__.columns}


def import_collection(collection_run_id, resume_id=None):
    from backend.services.batch_importer import import_batches
    return import_batches(collection_run_id, resume_id=resume_id)

