"""Admin-controlled, bounded real-source collection; no network on page load."""
import json,time,math,threading
from datetime import datetime,timezone,timedelta
from sqlalchemy import select,func
from backend.database import Session
from backend.models import CollectionRun,RawRequest,RawRecord,Job,ImportRun,QualityIssue,now
from backend.services import tasks
from backend.services.mohrss_campaign_scope import PATH,NETWORK_ERRORS,check
from backend.services.mohrss_progress import progress,TARGETS,should_pause
from backend.services.mohrss_unique_collector import collect_segment
from backend.services.batch_importer import import_batches
from backend.services.mohrss_execution import begin_execution,write_execution
from backend.config import ROOT
from backend.services.quality import LIMITATION_TYPES
from backend.services.mohrss_empty_recovery import eligible as empty_recovery_eligible

OUT=ROOT/'logs/mohrss-formal'
RESTART='服务重启中断任务；已提交数据和证据保留'
launch_lock=threading.Lock()

def permit():
    if not PATH.is_file():
        raise ValueError('未配置本地采集许可，在线采集已关闭')
    return json.loads(PATH.read_text(encoding='utf-8'))
def save_permit(value):
    temp=PATH.with_suffix('.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(PATH)

def status(db):
    p=permit();run=db.get(CollectionRun,p.get('campaign_run_id'))
    if not run:raise ValueError('未登记正式批次')
    counts=progress(db,run.id)
    completed=list(db.scalars(select(ImportRun).where(ImportRun.collection_run_id==run.id,ImportRun.status=='completed')))
    rawids=select(RawRecord.id).join(RawRequest).where(RawRequest.collection_run_id==run.id)
    described=db.scalar(select(func.count()).select_from(Job).where(Job.source_id==run.source_id,Job.description.is_not(None)))
    return {**counts,'final_target':100000,'current_page':run.config.get('next_page'),
        'status':run.status,'error':run.error,'active':tasks.state['active'],
        'pause_requested':bool(run.config.get('pause_requested')),'blocked':bool(run.config.get('blocked')),
        'success_pages':run.success_pages,'failed_pages':run.failed_pages,'offline_accepted_pages':len(run.config.get('offline_reviews',[])),
        'inserted_count':sum(r.inserted_count for r in completed),'updated_count':sum(r.updated_count for r in completed),
        'described_jobs':described,'description_coverage':described/counts['database_unique_jobs'] if counts['database_unique_jobs'] else 0,
        'quality_events':db.scalar(select(func.count()).select_from(QualityIssue).where(QualityIssue.raw_record_id.in_(rawids),QualityIssue.severity!='info',~QualityIssue.issue_type.in_(LIMITATION_TYPES))),
        'source_limitation_events':db.scalar(select(func.count()).select_from(QualityIssue).where(QualityIssue.raw_record_id.in_(rawids),QualityIssue.issue_type.in_(LIMITATION_TYPES))),
        'privacy_pending_records':db.scalar(select(func.count()).select_from(QualityIssue).where(QualityIssue.raw_record_id.in_(rawids),QualityIssue.issue_type=='privacy_pending_review')),
        'can_start':not tasks.state['active'] and not counts['stage_reached'] and (not run.config.get('blocked') or run.error in NETWORK_ERRORS|{RESTART} or empty_recovery_eligible(db,run)),
        'concurrency_limit':5,'request_interval_seconds':2,
        'empty_recovery_available':empty_recovery_eligible(db,run),
        'approved_target':p['unique_target'],'next_target':next((n for n in TARGETS if n>p['unique_target']),None)}

def confirm_next(db,target,confirmation,actor):
    with launch_lock:return _confirm_next(db,target,confirmation,actor)

def _confirm_next(db,target,confirmation,actor):
    p=permit();run=db.get(CollectionRun,p['campaign_run_id'])
    current=status(db)
    if tasks.state['active'] or run.config.get('blocked') or not current['stage_reached']:
        raise ValueError('当前阶段未完成或仍有异常，不能批准下一阶段')
    if target!=current['next_target'] or confirmation!=f'确认推进到{target}个唯一真实岗位':
        raise ValueError('必须明确确认紧邻的下一阶段，不允许跳阶段')
    approval={'target':target,'actor':actor,'confirmed_at':now().isoformat(),'confirmation':confirmation}
    attempts=db.scalar(select(func.count()).select_from(RawRequest).where(RawRequest.collection_run_id==run.id,RawRequest.evidence_kind!='offline_review'))
    budget=min(15000,attempts+2*math.ceil((target-current['database_unique_jobs'])/20))
    run.config={**run.config,'unique_target':target,'max_new_pages':budget,'stage_approvals':[*run.config.get('stage_approvals',[]),approval]}
    run.status='paused';run.error=None
    p.update(active=False,unique_target=target,max_new_pages=budget,stage_approvals=[*p.get('stage_approvals',[]),approval])
    db.commit();save_permit(p)
    return approval

def request_pause(db,run_id):
    p=permit()
    if run_id!=p['campaign_run_id']:raise ValueError('批次不是当前正式阶段')
    run=db.get(CollectionRun,run_id)
    run.config={**run.config,'pause_requested':True}
    db.commit()
    return {'pause_requested':True,'note':'当前请求结束后暂停，已获取数据会完成本地入库'}

def launch(run_id,confirmation,actor):
    with launch_lock:return _launch(run_id,confirmation,actor)

def _launch(run_id,confirmation,actor):
    if tasks.state['active']:raise RuntimeError('已有任务在运行')
    p=permit()
    if run_id!=p.get('campaign_run_id'):raise ValueError('不能新建替代批次绕过停止')
    if confirmation!=f"确认采集到{p['unique_target']}个唯一真实岗位":raise ValueError('需要明确确认当前范围')
    with Session.begin() as db:
        run=db.get(CollectionRun,run_id)
        if should_pause(progress(db,run_id)['database_unique_jobs'],p['unique_target']):raise ValueError('本阶段已达到目标')
        last=db.scalar(select(RawRequest).where(RawRequest.collection_run_id==run_id).order_by(RawRequest.id.desc()).limit(1))
        if last and last.http_status in (401,403,429):raise ValueError('明确访问限制不可通过恢复按钮解除')
        empty_recovery=empty_recovery_eligible(db,run)
        allowed=NETWORK_ERRORS|{None,'operator_paused',RESTART,'interrupted_before_commit'}
        if run.error not in allowed and not empty_recovery:raise ValueError('此异常需要单独审核，不能用恢复按钮解除')
        cancellation_after_network=(run.error in NETWORK_ERRORS and last and last.failure_reason in
            {'cancelled_after_stop','stopped_after_prior_anomaly'})
        if last and not last.success and last.failure_reason not in NETWORK_ERRORS|{'interrupted_before_commit'} and not empty_recovery and not cancellation_after_network:
            raise ValueError('最后失败页面尚未审核')
        run.config={**run.config,'blocked':False,'pause_requested':False,'network_enabled':True,
            'admin_confirmations':[*run.config.get('admin_confirmations',[]),{'at':now().isoformat(),'actor':actor,'confirmation':confirmation,'previous_error':run.error,'empty_recovery_page':last.page if empty_recovery else None}]}
        run.error=None;run.status='paused'
    p.update(active=True,expires_at=(datetime.now(timezone.utc)+timedelta(hours=12)).isoformat())
    save_permit(p)
    try:
        with Session() as db:check(db,'campaign',run_id)
        return tasks.submit('MOHRSS 正式采集',execute,run_id)
    except Exception:
        p.update(active=False);save_permit(p)
        with Session.begin() as db:
            run=db.get(CollectionRun,run_id);run.config={**run.config,'network_enabled':False}
        raise

def execute(run_id):
    execution_id,directory,_=begin_execution(OUT)
    started=time.perf_counter();stop=None;segments=[]
    try:
        while True:
            with Session() as db:
                run=db.get(CollectionRun,run_id);target=run.config['unique_target']
                if should_pause(progress(db,run_id)['database_unique_jobs'],target):stop='unique_target_reached';break
                if run.config.get('pause_requested'):stop='operator_paused';break
            segment=collect_segment(run_id)
            timings=[]
            result=import_batches(run_id,incremental=True,timing_callback=timings.append)
            with Session() as db:current=progress(db,run_id)
            record={'segment':segment,'import':result,'timings':timings,'progress':current}
            segments.append(record);write_execution(directory,f'segment-{len(segments):04}.json',record)
            if segment['reason']:stop=segment['reason'];break
            if should_pause(current['database_unique_jobs'],target):stop='unique_target_reached';break
            if segment['pause_reason'] in ('operator_paused','request_budget_reached','website_pages_exhausted') or not segment['collected_pages']:
                stop=segment['pause_reason'] or 'no_new_pages';break
    except Exception as exc:
        stop=type(exc).__name__
    finally:
        with Session.begin() as db:
            run=db.get(CollectionRun,run_id)
            run.status='paused' if stop in ('unique_target_reached','operator_paused') else 'partial_failed'
            run.error=None if run.status=='paused' else (run.error or stop)
            run.config={**run.config,'network_enabled':False,'stage_stop_reason':stop,'execution_id':execution_id}
            run.ended_at=now();current=progress(db,run_id)
        p=permit();p.update(active=False,closed_at=now().isoformat(),close_reason=stop);save_permit(p)
        record={'run_id':run_id,'execution_id':execution_id,'stop_reason':stop,'elapsed_seconds':time.perf_counter()-started,'progress':current}
        write_execution(directory,'result.json',record)
        (OUT/'latest.json').write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    if stop=='unique_target_reached':
        replay=import_batches(run_id);write_execution(directory,'idempotency.json',replay)
        if replay['inserted_count'] or replay['updated_count']:raise RuntimeError('重复导入发生变化，需要调查')
