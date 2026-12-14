from backend.services.queries import public_job
from sqlalchemy import select
from typing import Annotated
from fastapi import APIRouter,Depends,Query,HTTPException
from sqlalchemy import select
from backend.database import get_db
from backend.models import Job,Skill,JobSkill
from backend.schemas.filters import JobFilters
from backend.services.queries import jobs_page
from backend.services.trace import row_dict

router=APIRouter(prefix='/api/jobs',tags=['岗位查询'])


@router.get('')
def jobs(filters:Annotated[JobFilters,Query()],db=Depends(get_db)):
    return jobs_page(db,filters)


@router.get('/{job_id}')
def detail(job_id:int,db=Depends(get_db)):
    job=db.scalar(select(Job).where(Job.id==job_id,public_job()))
    if job is None:
        raise HTTPException(404,'岗位不存在')
    result=row_dict(job)
    return result
