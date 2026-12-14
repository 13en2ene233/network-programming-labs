"""Operator-confirmed recovery of the same campaign; restrictions are not resumable."""
import json
from datetime import datetime,timezone,timedelta
from sqlalchemy import select
from backend.models import CollectionRun,RawRequest,now
from backend.services.mohrss_campaign_scope import NETWORK_ERRORS
from backend.services import mohrss_campaign_scope as scope
from backend.services.mohrss_execution import worker_is_alive

def prepare_manual_resume(db,run_id,failed_request_id,confirmation_note):
    if not confirmation_note or len(confirmation_note.strip())<10:raise ValueError('须记录本次人工确认的明确说明')
    p=json.loads(scope.PATH.read_text(encoding='utf-8'))
    if p.get('campaign_run_id')!=run_id or p.get('unique_target')!=10000:raise ValueError('只能恢复同一个已授权阶段')
    run=db.get(CollectionRun,run_id)
    last=db.scalar(select(RawRequest).where(RawRequest.collection_run_id==run_id,RawRequest.success==False).order_by(RawRequest.id.desc()).limit(1))
    if not run or not last or last.id!=failed_request_id:raise ValueError('确认没有指向当前最后一次失败')
    interrupted=last.failure_reason=='interrupted_before_commit' and run.error in (None,'interrupted','interrupted_before_commit','服务重启中断任务；已提交数据和证据保留')
    if interrupted or run.config.get('worker_identity'):
        if worker_is_alive(run.config.get('worker_identity')):raise ValueError('原采集进程仍在运行，不能重复启动')
    if p.get('active') and not interrupted:raise ValueError('当前许可仍在运行，不能重复启动')
    if not interrupted and (run.error not in NETWORK_ERRORS or last.failure_reason not in NETWORK_ERRORS):raise ValueError('访问限制、分页或数据异常不可用普通网络恢复入口解除')
    if run.config.get('stage_stop_reason')=='unique_target_reached':raise ValueError('阶段已完成，不能继续凑页数')
    approval={'run_id':run_id,'failed_request_id':last.id,'page':last.page,'reason':last.failure_reason,'confirmed_at':now().isoformat(),'note':confirmation_note.strip()}
    run.config={**run.config,'blocked':False,'network_enabled':True,'next_page':last.page,
        'recovery_history':[*run.config.get('recovery_history',[]),approval]}
    run.error=None;run.status='paused'
    p.update(active=True,expires_at=(datetime.now(timezone.utc)+timedelta(hours=3)).isoformat(),
        resume_approvals=[*p.get('resume_approvals',[]),approval])
    return p,approval
