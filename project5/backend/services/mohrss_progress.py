"""Count evidence snapshots separately from page positions and real unique jobs."""
from sqlalchemy import select,func
from backend.models import Source,CollectionRun,RawRequest,RawRecord,Job

TARGETS=(10000,30000,60000,100000)
def should_pause(unique_jobs,target):
    if target not in TARGETS:raise ValueError('未支持的阶段目标')
    return unique_jobs>=min(target,100000)

def progress(db,run_id=None):
    sid=db.scalar(select(Source.id).where(Source.name=='mohrss'))
    if sid is None:raise ValueError('真实MOHRSS来源不存在')
    run=db.get(CollectionRun,run_id) if run_id else db.scalar(select(CollectionRun).where(CollectionRun.source_id==sid).order_by(CollectionRun.started_at.desc()).limit(1))
    if run and run.source_id!=sid:raise ValueError('批次不是正式MOHRSS来源')
    successful=select(RawRequest.id).join(CollectionRun).where(CollectionRun.source_id==sid,RawRequest.success==True)
    pages=list(db.scalars(select(RawRequest.page).where(RawRequest.id.in_(successful)).distinct()))
    count=db.scalar(select(func.count()).select_from(Job).where(Job.source_id==sid))
    raw_count=db.scalar(select(func.count()).select_from(RawRecord).where(RawRecord.raw_request_id.in_(successful)))
    snapshot_count=db.scalar(select(func.count()).select_from(RawRequest).where(RawRequest.id.in_(successful)))
    batch=duplicates=0
    if run:
        batch_ids=select(RawRecord.source_job_id).join(RawRequest).where(RawRequest.collection_run_id==run.id,RawRequest.success==True,RawRecord.source_job_id.is_not(None),RawRecord.source_job_id!='').distinct()
        batch=db.scalar(select(func.count()).select_from(batch_ids.subquery()))
        previous=select(RawRecord.source_job_id).join(RawRequest).join(CollectionRun).where(CollectionRun.source_id==sid,CollectionRun.started_at<run.started_at,RawRequest.success==True).distinct()
        duplicates=db.scalar(select(func.count()).select_from(batch_ids.where(RawRecord.source_job_id.in_(previous)).subquery()))
    contiguous=0
    for n in sorted(pages):
        if n==contiguous+1:contiguous=n
        elif n>contiguous+1:break
    target=(run.config or {}).get('unique_target',10000) if run else 10000
    return dict(run_id=run.id if run else None,successful_page_snapshots=snapshot_count,successful_page_positions=len(pages),
        continuous_success_through=contiguous,cumulative_raw_records=raw_count,batch_unique_ids=batch,historical_duplicate_ids=duplicates,
        database_unique_jobs=count,remaining_to_100000=max(0,100000-count),stage_target=target,remaining_to_stage=max(0,target-count),
        stage_reached=should_pause(count,target),next_stage_requires_confirmation=True,
        definitions={'successful_page_snapshots':'成功请求快照累计数；历史同页多次成功分别计入',
            'successful_page_positions':'历史成功页码去重；深页成功不代表中间页全部成功',
            'historical_duplicate_ids':'本批唯一ID中，在更早采集批次已经出现的ID数'})
