from backend.services.queries import active_source_ids,active_job
from backend.services.offline_samples import source_status
from fastapi import APIRouter,Depends,HTTPException,Query
from pydantic import BaseModel, Field
from typing import Literal
from sqlalchemy import select,func
from backend.database import get_db
from backend.models import (Source,CollectionRun,RawRequest,RawRecord,QualityIssue,ImportRun,BenchmarkRun,Job)
from backend.services import tasks
from backend.services.importer import import_collection
from backend.services.description_importer import import_descriptions
from backend.services.mohrss_collector import collect as collect_mohrss
from backend.services.quality import CATEGORY_TYPES, LIMITATION_TYPES
from backend.services.trace import row_dict,raw_trace

from backend.routers.auth import require_admin

router=APIRouter(prefix='/api/admin',tags=['实验管理'],dependencies=[Depends(require_admin)])

@router.get('/mohrss/progress')
def mohrss_progress(run_id:str|None=None,db=Depends(get_db)):
    from backend.services.mohrss_progress import progress
    try:return progress(db,run_id)
    except ValueError as exc:raise HTTPException(422,str(exc)) from exc


@router.get('/overview')
def overview(db=Depends(get_db)):
    return dict(task=tasks.state.copy(),sources=[row_dict(x) for x in db.scalars(select(Source).where(Source.id.in_(active_source_ids())))],
        runs=[compact_run(x) for x in db.scalars(select(CollectionRun).where(CollectionRun.source_id.in_(active_source_ids())).order_by(CollectionRun.started_at.desc()).limit(20))],
        imports=[row_dict(x) for x in db.scalars(select(ImportRun).join(CollectionRun).where(CollectionRun.source_id.in_(active_source_ids())).order_by(ImportRun.started_at.desc()).limit(20))],
        benchmarks=[],source_status=source_status(db))


def compact_run(run):
    item=row_dict(run);cfg=dict(item['config'])
    cfg.pop('pages',None)
    cfg['sessions']=cfg.get('sessions',[])[-3:]
    item['config']=cfg
    return item


def start(action,fn,*args):
    try:
        return tasks.submit(action,fn,*args)
    except RuntimeError as exc:
        raise HTTPException(409,str(exc)) from exc


class BossResearchInput(BaseModel):
    keyword: str = Field(default="", max_length=80)
    city: str = Field(default="", max_length=40)
    max_pages: int = Field(default=1, ge=1, le=100)
    concurrency: int = Field(default=2, ge=1, le=2)


@router.post('/boss/collect', status_code=202)
def collect_boss_research(body: BossResearchInput):
    from backend.services.boss_research import collect_small_sample
    return start('BOSS 学术研究小样本采集', collect_small_sample,
        body.keyword, body.city, body.max_pages, 9222, body.concurrency)


@router.get('/boss/status')
def boss_research_status(db=Depends(get_db)):
    from backend.services.boss_campaign import read_state
    task=tasks.state.copy()
    if read_state().get('status')=='running':
        task.update(active=True,action='BOSS 累计五万唯一岗位',error=None)
    run = db.scalar(select(CollectionRun).join(Source).where(
        Source.name == 'boss_zhipin_research').order_by(CollectionRun.started_at.desc()).limit(1))
    if run is None:
        return {'task':task, 'latest_run':None, 'jobs':0}
    jobs=list(db.scalars(select(Job).where(Job.source_id == run.source_id).order_by(Job.id.desc()).limit(20)))
    batch_id=run.config.get('batch_id')
    batch_runs=[]
    if batch_id:
        for item in db.scalars(select(CollectionRun).where(CollectionRun.source_id==run.source_id,
                CollectionRun.config['batch_id'].as_string()==batch_id).order_by(CollectionRun.started_at)):
            imported=db.get(ImportRun,item.config['import_run_id'])
            batch_runs.append({'id':item.id,'keyword':item.config.get('keyword'),
                'city':item.config.get('city'),'status':item.status,'error':item.error,
                'success_pages':item.success_pages,'max_pages':item.total_pages,
                'raw_count':item.raw_record_count,'inserted':imported.inserted_count,
                'updated':imported.updated_count,'skipped':imported.skipped_count})
    return {'task':task, 'latest_run':compact_run(run),
        'batch_id':batch_id,'batch_runs':batch_runs,
        'failures':[{'page':req.page,'reason':req.failure_reason} for req in db.scalars(
            select(RawRequest).where(RawRequest.collection_run_id==run.id,RawRequest.success==False)
            .order_by(RawRequest.page).limit(10))],
        'jobs':db.scalar(select(func.count()).select_from(Job).where(Job.source_id == run.source_id)),
        'sample_jobs':[{'id':job.id,'title':job.title,'company':job.company,
            'salary_raw':job.salary_raw,'raw_record_id':job.raw_record_id} for job in jobs]}


class BossBatchSearch(BaseModel):
    keyword: str = Field(default='',max_length=80)
    city: str = Field(default='',max_length=40)
    max_pages: int = Field(default=1,ge=1,le=100)


@router.get('/boss/campaign')
def boss_campaign_status():
    from backend.services.boss_campaign import status
    return status()


@router.post('/boss/campaign',status_code=202)
def boss_campaign_start(resume:bool=False):
    from backend.services.boss_campaign import run_campaign,validate_start
    try:validate_start(resume)
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    return start('BOSS 累计五万唯一岗位',run_campaign,resume)


@router.post('/boss/campaign/pause',status_code=202)
def boss_campaign_pause():
    from backend.services.boss_campaign import request_pause
    return request_pause()


@router.post('/boss/campaign/recover',status_code=202)
def boss_campaign_recover():
    from backend.services.boss_campaign import run_campaign,validate_recovery
    try:validate_recovery()
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    return start('BOSS 累计任务人工确认恢复',run_campaign,False,True)


@router.post('/boss/campaign/continue-next-group',status_code=202)
def boss_campaign_next_group():
    from backend.services.boss_campaign import validate_changed_group,continue_after_changed_group
    try:validate_changed_group()
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc
    return start('BOSS 结束变化搜索组并继续',continue_after_changed_group)


class BossBatchInput(BaseModel):
    searches: list[BossBatchSearch] = Field(min_length=1,max_length=4)
    workers: int = Field(default=4,ge=1,le=4)


@router.post('/boss/batch',status_code=202)
def collect_boss_batch(body:BossBatchInput):
    from backend.services.boss_batch import collect_batch
    return start('BOSS 多搜索任务采集',collect_batch,[item.model_dump() for item in body.searches],body.workers)



class SourceInput(BaseModel):
    url: str
    authorized: bool = False
    scope: Literal['first_page_snapshot','all_pages'] = 'first_page_snapshot'
    max_pages: int = Field(default=100, ge=1, le=500)


@router.post('/source/check')
async def check_source(body:SourceInput):
    raise HTTPException(409,'本阶段仅使用本地真实样本，已禁用联网采集与预检')

@router.post('/collect',status_code=202)
def collect(body:SourceInput|None=None):
    raise HTTPException(409,'本阶段仅使用本地真实样本，已禁用联网采集')


@router.post('/mohrss/collect',status_code=202)
def start_mohrss(body:dict|None=None,user=Depends(require_admin)):
    from backend.services.mohrss_admin import permit,launch
    try:return launch(permit()['campaign_run_id'],(body or {}).get('confirmation',''),user.username)
    except (ValueError,RuntimeError) as exc:raise HTTPException(409,str(exc)) from exc


@router.post('/mohrss/resume/{run_id}',status_code=202)
def resume_mohrss(run_id:str,body:dict|None=None,user=Depends(require_admin)):
    from backend.services.mohrss_admin import launch
    try:return launch(run_id,(body or {}).get('confirmation',''),user.username)
    except (ValueError,RuntimeError) as exc:raise HTTPException(409,str(exc)) from exc

@router.get('/mohrss/control')
def mohrss_control(db=Depends(get_db)):
    from backend.services.mohrss_admin import status
    return status(db)

@router.post('/mohrss/pause/{run_id}')
def pause_mohrss(run_id:str,db=Depends(get_db)):
    from backend.services.mohrss_admin import request_pause
    try:return request_pause(db,run_id)
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc

class StageConfirmation(BaseModel):
    target:Literal[10000,30000,60000,100000]
    confirmation:str

@router.post('/mohrss/confirm-stage')
def confirm_mohrss(body:StageConfirmation,db=Depends(get_db),user=Depends(require_admin)):
    from backend.services.mohrss_admin import confirm_next
    try:return confirm_next(db,body.target,body.confirmation,user.username)
    except ValueError as exc:raise HTTPException(409,str(exc)) from exc


@router.post('/import/{run_id}',status_code=202)
def import_run(run_id:str,db=Depends(get_db)):
    run=db.get(CollectionRun,run_id)
    if not run or run.source_id not in db.scalars(active_source_ids()).all() or run.status not in ('completed','partial_failed','paused'):
        raise HTTPException(400,'请选择已完成或部分失败的采集批次')
    if run.config.get('mode')=='description_supplement':
        return start('描述补充',import_descriptions,run_id)
    return start('ETL / 导入',import_collection,run_id)


@router.post('/benchmark',status_code=202)
def benchmark():
    raise HTTPException(409,'本阶段样本仅60条，旧模拟数据索引实验已暂停')


@router.post('/import-resume/{import_id}',status_code=202)
def resume_import(import_id:str,db=Depends(get_db)):
    run=db.get(ImportRun,import_id)
    if not run: raise HTTPException(404,'导入批次不存在')
    return start('恢复分批导入',import_collection,run.collection_run_id,run.id)

class FaultBody(BaseModel):
    enabled:bool

@router.post('/faults')
async def faults(body:FaultBody):
    raise HTTPException(409,'本阶段不启用模拟故障源')

@router.get('/source')
def source(db=Depends(get_db)):
    return source_status(db)


def page_result(db,statement,model,page,page_size):
    total=db.scalar(select(func.count()).select_from(statement.subquery()))
    return {'total':total,'page':page,'page_size':page_size,
            'items':[row_dict(x) for x in db.scalars(statement.order_by(model.id.desc()).offset((page-1)*page_size).limit(page_size))]}


@router.get('/requests')
def requests(run_id:str,failures:bool=False,page:int=Query(1,ge=1),page_size:int=Query(30,ge=1,le=100),
             status:Literal['success','failed']|None=None,db=Depends(get_db)):
    stmt=select(RawRequest).where(RawRequest.collection_run_id==run_id)
    if failures:
        stmt=stmt.where(RawRequest.success==False)
    if status: stmt=stmt.where(RawRequest.success==(status=='success'))
    return page_result(db,stmt,RawRequest,page,page_size)


@router.get('/raw-records')
def records(run_id:str,page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),db=Depends(get_db)):
    stmt=select(RawRecord).join(RawRequest).where(RawRequest.collection_run_id==run_id)
    return page_result(db,stmt,RawRecord,page,page_size)


@router.get('/raw-records/{raw_id}')
def record(raw_id:int,db=Depends(get_db)):
    return raw_trace(db,raw_id)


@router.get('/quality')
def quality(run_id:str,page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),include_normalized:bool=False,
            category:Literal['missing','invalid','unknown_code','normalization','source_limitation','snapshot_omission','duplicate','privacy']|None=None,
            issue_type:str|None=Query(None,max_length=100),db=Depends(get_db)):
    stmt=select(QualityIssue).join(RawRecord).join(RawRequest).where(RawRequest.collection_run_id==run_id)
    if not include_normalized:
        stmt=stmt.where(QualityIssue.severity!='info')
    if category: stmt=stmt.where(QualityIssue.issue_type.in_(CATEGORY_TYPES[category]))
    if issue_type: stmt=stmt.where(QualityIssue.issue_type==issue_type)
    return page_result(db,stmt,QualityIssue,page,page_size)


@router.get('/quality-summary')
def quality_summary(run_id:str,db=Depends(get_db)):
    from sqlalchemy import case
    base=select(QualityIssue.id).join(RawRecord).join(RawRequest).where(RawRequest.collection_run_id==run_id)
    issue=QualityIssue.issue_type
    actual=~issue.in_(LIMITATION_TYPES) & (QualityIssue.severity!='info')
    stmt=select(func.count().label('total_event_count'),
        func.count(case((actual,QualityIssue.id))).label('quality_event_count'),
        func.count(func.distinct(case((actual,QualityIssue.raw_record_id)))).label('affected_records'),
        func.count(case((issue.in_(CATEGORY_TYPES['source_limitation']),QualityIssue.id))).label('source_limitation_events'),
        func.count(case((issue.in_(CATEGORY_TYPES['snapshot_omission']),QualityIssue.id))).label('snapshot_omission_events'),
        func.count(func.distinct(case((issue.in_(LIMITATION_TYPES),QualityIssue.raw_record_id)))).label('limitation_affected_records')
    ).where(QualityIssue.id.in_(base))
    return dict(db.execute(stmt).mappings().one())


from typing import Annotated
from sqlalchemy import delete
from backend.models import Job, JobSkill, Favorite
from backend.services.locking import exclusive_work

class DeleteJobsBody(BaseModel):
    job_ids: list[Annotated[int, Field(strict=True, gt=0)]] = Field(min_length=1, max_length=100)

@router.post('/jobs/delete')
def delete_jobs(body: DeleteJobsBody, db=Depends(get_db)):
    # 与导入及索引实验共用数据库锁；所有关联删除在同一事务中提交。
    try:
        with exclusive_work():
            ids=list(db.scalars(select(Job.id).where(Job.id.in_(set(body.job_ids)),active_job()).with_for_update()))
            db.execute(delete(Favorite).where(Favorite.job_id.in_(ids)))
            db.execute(delete(JobSkill).where(JobSkill.job_id.in_(ids)))
            db.execute(delete(Job).where(Job.id.in_(ids)))
            db.commit()
            return {'deleted_count':len(ids),'deleted_ids':ids}
    except RuntimeError as exc:
        db.rollback()
        raise HTTPException(409,str(exc)) from exc
    except Exception:
        db.rollback()
        raise
