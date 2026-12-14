from typing import Annotated
from fastapi import APIRouter, Depends, Query, HTTPException
from sqlalchemy import select, delete
from sqlalchemy.dialects.mysql import insert
from backend.database import get_db
from backend.models import Favorite, Job
from backend.routers.auth import require_user
from backend.schemas.filters import JobFilters
from backend.services.queries import jobs_page,public_job

router=APIRouter(prefix='/api/favorites',tags=['我的收藏'])

@router.get('')
def favorites(filters:Annotated[JobFilters,Query()],user=Depends(require_user),db=Depends(get_db)):
    return jobs_page(db,filters,[Job.id.in_(select(Favorite.job_id).where(Favorite.user_id==user.id))],source_override='all_public')

@router.get('/status')
def status(job_ids:Annotated[list[int],Query(max_length=100)],user=Depends(require_user),db=Depends(get_db)):
    return {'job_ids':list(db.scalars(select(Favorite.job_id).where(Favorite.user_id==user.id,Favorite.job_id.in_(job_ids))))}

@router.put('/{job_id}')
def save(job_id:int,user=Depends(require_user),db=Depends(get_db)):
    if db.scalar(select(Job).where(Job.id==job_id,public_job())) is None:
        raise HTTPException(404,'岗位不存在')
    stmt=insert(Favorite).values(user_id=user.id,job_id=job_id)
    db.execute(stmt.on_duplicate_key_update(job_id=stmt.inserted.job_id))
    db.commit()
    return {'job_id':job_id,'saved':True}

@router.delete('/{job_id}')
def remove(job_id:int,user=Depends(require_user),db=Depends(get_db)):
    db.execute(delete(Favorite).where(Favorite.user_id==user.id,Favorite.job_id==job_id))
    db.commit()
    return {'job_id':job_id,'saved':False}
