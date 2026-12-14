from typing import Annotated
from typing import Literal
from fastapi import APIRouter,Depends,Query,HTTPException
from backend.database import get_db
from backend.schemas.filters import JobFilters
from backend.services.statistics import summary,series

router=APIRouter(prefix='/api/stats',tags=['统计分析'])

@router.get('/revision')
def revision(source:Literal['mohrss','boss_zhipin_research']='mohrss',db=Depends(get_db)):
    from sqlalchemy import select,func
    from backend.models import Job
    from backend.services.queries import source_job
    count,latest,updated=db.execute(select(func.count(),func.max(Job.id),func.max(Job.updated_at)).where(source_job(source))).one()
    return {'count':count,'latest_id':latest,'updated_at':str(updated)}


@router.get('/summary')
def get_summary(filters:Annotated[JobFilters,Query()],db=Depends(get_db)):
    return summary(db,filters)


@router.get('/{kind}')
def get_series(kind:str,filters:Annotated[JobFilters,Query()],db=Depends(get_db)):
    if kind not in ('regions','categories','salary'):
        raise HTTPException(404,'统计类型不存在')
    return series(db,kind,filters)
