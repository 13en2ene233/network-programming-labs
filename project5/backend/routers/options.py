from fastapi import APIRouter,Depends
from typing import Literal
from sqlalchemy import select
from backend.database import get_db
from backend.models import Job
from backend.services.queries import source_job
router=APIRouter()
@router.get('/api/options',tags=['岗位查询'])
def options(source:Literal['mohrss','boss_zhipin_research']='mohrss',db=Depends(get_db)):
    return {key:list(db.scalars(select(col).where(source_job(source),col.is_not(None)).distinct().order_by(col))) for key,col in [('regions',Job.region_name),('categories',Job.job_category),('educations',Job.education),('job_types',Job.job_type)]}
