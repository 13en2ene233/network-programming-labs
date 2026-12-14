"""Explicit scope for this diagnostic and first unique-ID stage; never a general unlock."""
import json
from datetime import datetime,timezone
from sqlalchemy import select
from backend.config import ROOT
from backend.models import CollectionRun,Source,RawRequest

PATH=ROOT/'logs/mohrss-100k/permission.json'
PAGES=(139,500,1000,2500,5000,6000)
NETWORK_ERRORS={'RemoteProtocolError','ReadTimeout','ConnectTimeout','ConnectError','ReadError','WriteError','PoolTimeout'}

def check(db,kind,run_id=None,page=None):
    p=json.loads(PATH.read_text(encoding='utf-8'))
    if not p.get('active') or not p.get('user_confirmed_source_permission') or not p.get('permission_basis'):
        raise ValueError('本轮许可未开启或缺少来源许可依据')
    if datetime.now(timezone.utc)>=datetime.fromisoformat(p['expires_at']):raise ValueError('本轮许可过期')
    targets=(10000,30000,60000,100000)
    if p.get('allowed_diagnostic_pages')!=list(PAGES) or p.get('unique_target') not in targets or not 1<=p.get('max_new_pages',0)<=15000:
        raise ValueError('本轮范围配置被改变')
    if p['unique_target']!=10000 and not any(a.get('target')==p['unique_target'] for a in p.get('stage_approvals',[])):
        raise ValueError('后续阶段尚未单独确认')
    if kind=='diagnostic':
        if page is not None and page not in PAGES:raise ValueError('不在六页诊断范围')
    elif kind=='campaign':
        if not p.get('diagnostic_passed'):raise ValueError('深页诊断尚未通过')
        if run_id!=p.get('campaign_run_id'):raise ValueError('采集批次未授权')
    else:raise ValueError('未知许可类型')
    sid=db.scalar(select(Source.id).where(Source.name=='mohrss'))
    restriction=db.scalar(select(RawRequest.id).join(CollectionRun).where(CollectionRun.source_id==sid,
        RawRequest.http_status.in_([401,403,429]),RawRequest.success==False).limit(1))
    if restriction:raise ValueError('存在明确访问限制记录，不能按普通网络错误恢复')
    for r in db.scalars(select(CollectionRun).where(CollectionRun.source_id==sid)):
        if r.config.get('blocked') and r.error:
            # Only the explicitly confirmed historic ordinary network error can be retried.
            if r.id!=p.get('confirmed_recovery_run_id') or r.error not in NETWORK_ERRORS:
                raise ValueError('存在未解除的停止记录，不允许换批继续：'+r.id)
    return p
