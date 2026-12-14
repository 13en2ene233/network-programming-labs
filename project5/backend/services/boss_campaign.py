"""Bounded cumulative searches. Checkpoints never authorize retrying restricted runs."""
import json
import threading
from datetime import datetime, timezone
from sqlalchemy import select, func
from backend.config import ROOT, LOG_DIR
from backend.database import Session
from backend.models import Source, Job, CollectionRun, ImportRun, RawRequest
from backend.services.boss_research import SOURCE_NAME
from backend.services.boss_batch import collect_batch
from backend.services.boss_concurrent import StartGate
from backend.services.evidence import new_run_id
from backend.services.locking import exclusive_work

STATE_PATH = LOG_DIR / 'boss-campaign.json'
PAUSE_PATH = LOG_DIR / 'boss-campaign.pause'
guard = threading.RLock()
pause_requested = threading.Event()
RESTART_ERROR = '服务重启中断任务；已提交数据和证据保留'
KEYWORDS = ('销售','客服','行政','财务','会计','运营','人事','市场','采购','物流',
    '仓库','生产','普工','技工','机械','电气','质量','设计','软件','Java','Python',
    '测试','数据','产品','餐饮','服务员','保安','司机','教师','护士','医药','建筑')


def plan():
    cities = json.loads((ROOT/'vendor/boss-zhipin-scraper/data/city_codes.json').read_text(encoding='utf-8'))
    return [dict(keyword=keyword, city=city, max_pages=20)
        for keyword in KEYWORDS for city in cities if city != '全国']


def unique_jobs():
    with Session() as db:
        return db.scalar(select(func.count()).select_from(Job).join(Source).where(Source.name==SOURCE_NAME))


def read_state():
    with guard:
        return json.loads(STATE_PATH.read_text(encoding='utf-8')) if STATE_PATH.exists() else {}


def save(state):
    with guard:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        state['checkpoint_at'] = datetime.now(timezone.utc).isoformat()
        temp = STATE_PATH.with_suffix('.tmp')
        temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(STATE_PATH)


def status():
    state = read_state()
    count = unique_jobs()
    state.update(unique_jobs=count, remaining=max(0,state.get('target',50000)-count))
    state['abandoned_searches']=sum(item['search_count'] for item in state.get('abandoned_groups',[]))
    state['completed_searches']=max(0,state.get('next_search',0)-state['abandoned_searches'])
    with Session() as db:
        runs = list(db.scalars(select(CollectionRun).where(
            CollectionRun.config['campaign_id'].as_string()==state.get('id','__none__'))))
        state['success_pages'] = sum(r.success_pages for r in runs)
        state['raw_records'] = sum(r.raw_record_count for r in runs)
        imports = [db.get(ImportRun,r.config['import_run_id']) for r in runs]
        for field in ('inserted_count','updated_count','skipped_count'):
            state[field] = sum(getattr(i,field) for i in imports if i)
    return state


def request_pause():
    pause_requested.set()
    PAUSE_PATH.parent.mkdir(parents=True,exist_ok=True)
    PAUSE_PATH.write_text(datetime.now(timezone.utc).isoformat(),encoding='utf-8')
    return {'accepted':True,'message':'当前搜索组完成后暂停；成功页面不会重采'}


def run_campaign(resume=False, recover=False, manual_reauth=False):
    if manual_reauth and not recover:
        raise ValueError('人工登录确认仅允许恢复原批次')
    searches = plan()
    if recover:
        validate_recovery(manual_reauth=manual_reauth)
    state = read_state() if resume or recover else {}
    if resume and state.get('status') != 'paused':
        raise ValueError('只允许恢复正常暂停的任务；异常任务需人工检查，不自动重试')
    if not resume and not recover:
        previous = read_state()
        if previous.get('status') in ('running','stopped'):
            raise ValueError('既有任务未正常结束，请检查停止原因；不能用新批次绕过限制')
        state = dict(id=new_run_id(),target=50000,next_search=0,total_searches=len(searches),
            started_at=datetime.now(timezone.utc).isoformat(),before_jobs=unique_jobs())
    pause_requested.clear()
    PAUSE_PATH.unlink(missing_ok=True)
    recovery_batch = state.get('last_batch_id') if recover else None
    if recover:
        state['recovery_history']=state.get('recovery_history',[])+[
            {'at':datetime.now(timezone.utc).isoformat(),'reason':state.get('reason'),
             'batch_id':recovery_batch,'manual_reauth':manual_reauth}]
    state.update(status='running',reason=None)
    save(state)
    gate = StartGate(12)
    no_progress = 0
    try:
        while unique_jobs() < state['target']:
            if pause_requested.is_set() or PAUSE_PATH.exists():
                state.update(status='paused',reason='user_pause'); break
            index = state['next_search']
            group = searches[index:index+4]
            if not group:
                state.update(status='stopped',reason='search_plan_exhausted'); break
            state['current_searches'] = group
            save(state)
            before = unique_jobs()
            recovery_args = {'resume_batch':recovery_batch} if recovery_batch else {}
            batch = collect_batch(group,4,target_jobs=state['target'],campaign_id=state['id'],shared_gate=gate,
                                  **recovery_args)
            recovery_batch = None
            state['last_batch_id'] = batch
            with Session() as db:
                runs = list(db.scalars(select(CollectionRun).where(CollectionRun.config['batch_id'].as_string()==batch)))
                failures = [r for r in runs if r.status != 'completed']
                if failures:
                    primary=next((r for r in failures if r.error!='cancelled_after_batch_stop'),failures[0])
                    state.update(status='stopped',reason=primary.error or 'incomplete_batch')
                    break
            state['next_search'] += len(group)
            after = unique_jobs()
            no_progress = no_progress+1 if after==before else 0
            save(state)
            if no_progress >= 3:
                state.update(status='stopped',reason='three_batches_without_new_jobs'); break
        if unique_jobs() >= state['target']:
            state.update(status='completed',reason='unique_target_reached')
    except Exception as exc:
        state.update(status='stopped',reason=type(exc).__name__)
        raise
    finally:
        state['final_jobs'] = unique_jobs()
        save(state)


def validate_start(resume=False):
    state = read_state()
    if resume and state.get('status') != 'paused':
        raise ValueError('没有可恢复的正常暂停任务')
    if not resume and state.get('status') in ('running','stopped'):
        raise ValueError('请先人工检查既有任务；异常停止后不自动重试或换批次')


def validate_recovery(manual_reauth=False):
    state=read_state()
    if state.get('status')!='stopped' or not state.get('last_batch_id'):
        raise ValueError('没有可检查恢复的异常批次')
    with Session() as db:
        runs=list(db.scalars(select(CollectionRun).where(
            CollectionRun.config['batch_id'].as_string()==state['last_batch_id'])))
        if not runs or any(r.config.get('campaign_id')!=state.get('id') for r in runs):
            raise ValueError('恢复证据与累计任务不匹配')
        reasons=[r.error for r in runs if r.status!='completed']
        if manual_reauth:
            # Explicit operator entry only; automatic/UI recovery remains blocked.
            # Resume the original batch and retain all page/response validation.
            if any(h.get('manual_reauth') and h.get('batch_id')==state['last_batch_id']
                   for h in state.get('recovery_history',[])):
                raise ValueError('此批次人工登录恢复已尝试过，需调查而非再次重试')
            if (state.get('reason') not in {'login_required','login_or_access_restriction_stop'}
                    or not reasons or state['reason'] not in reasons
                    or not set(reasons).issubset({state['reason'],'cancelled_after_batch_stop'})):
                raise ValueError('人工登录恢复证据不匹配；访问限制及分页异常禁止恢复')
            return
        if state.get('reason')=='browser_not_visible' and reasons and 'browser_not_visible' in reasons and set(reasons).issubset({'browser_not_visible','cancelled_after_batch_stop'}):
            return  # A fresh attempt still must pass the real browser visibility check.
        if state.get('reason')=='process_restart' and reasons and set(reasons)=={RESTART_ERROR}:
            return
        allowed={'list_response_not_captured','cancelled_after_batch_stop'}
        if not reasons or not set(reasons).issubset(allowed) or 'list_response_not_captured' not in reasons:
            raise ValueError('仅允许人工确认后的等待超时恢复；访问限制、验证和分页异常禁止恢复')


def reconcile_interrupted_campaign():
    """Repair a stale checkpoint only from restart-marked, contiguous DB evidence."""
    with exclusive_work():
        state=read_state()
        if state.get('status')!='running' or PAUSE_PATH.exists():
            return False
        with Session() as db:
            if db.scalar(select(CollectionRun.id).where(CollectionRun.status=='running').limit(1)):
                raise ValueError('仍有正在运行的数据库任务，拒绝校正检查点')
            latest=db.scalar(select(CollectionRun).where(
                CollectionRun.config['campaign_id'].as_string()==state['id'])
                .order_by(CollectionRun.started_at.desc()).limit(1))
            if latest is None:
                raise ValueError('找不到本累计任务的采集证据')
            batch_id=latest.config.get('batch_id')
            runs=list(db.scalars(select(CollectionRun).where(
                CollectionRun.config['batch_id'].as_string()==batch_id)))
            group=plan()[state['next_search']:state['next_search']+4]
            expected={(g['keyword'],g['city'],g['max_pages']) for g in group}
            actual={(r.config.get('keyword'),r.config.get('city'),r.config.get('max_pages')) for r in runs}
            if not group or len(runs)!=len(group) or actual!=expected or group!=state.get('current_searches'):
                raise ValueError('最新批次与当前搜索计划不一致')
            if any(r.config.get('campaign_id')!=state['id'] or r.status!='failed'
                   or r.error!=RESTART_ERROR for r in runs):
                raise ValueError('缺少明确的服务重启中断证据，拒绝改写状态')
            blocked={'access_restriction_stop','login_required','login_or_access_restriction_stop',
                     'pagination_metadata_mismatch','repeated_page_stop'}
            if db.scalar(select(RawRequest.id).join(CollectionRun).where(
                    CollectionRun.config['campaign_id'].as_string()==state['id'],
                    RawRequest.failure_reason.in_(blocked)).limit(1)):
                raise ValueError('历史存在访问或分页限制，禁止恢复')
            pages={}
            for run in runs:
                saved=list(db.scalars(select(RawRequest.page).where(
                    RawRequest.collection_run_id==run.id,RawRequest.success==True)))
                if sorted(saved)!=list(range(1,run.success_pages+1)):
                    raise ValueError('成功页证据不连续，不能恢复')
                if set(run.config.get('completed_pages',[]))!=set(saved):
                    raise ValueError('批次检查点与成功请求不一致')
                pages[run.id]=run.success_pages+1
        state['restart_history']=state.get('restart_history',[])+[{
            'at':datetime.now(timezone.utc).isoformat(),'old_status':state['status'],
            'old_checkpoint_at':state.get('checkpoint_at'),'old_last_batch_id':state.get('last_batch_id'),
            'batch_id':batch_id,'next_pages':pages,'evidence':RESTART_ERROR}]
        state.update(status='stopped',reason='process_restart',last_batch_id=batch_id)
        save(state)
        return True


def validate_changed_group():
    state=read_state()
    changed_reasons={'resume_page_changed','request_page_unconfirmed'}
    if state.get('status')!='stopped' or state.get('reason') not in changed_reasons:
        raise ValueError('此操作只处理恢复校验中的搜索结果变化，不处理网站访问限制')
    with Session() as db:
        runs=list(db.scalars(select(CollectionRun).where(
            CollectionRun.config['batch_id'].as_string()==state.get('last_batch_id',''))))
        if not runs or any(r.config.get('campaign_id')!=state.get('id') for r in runs):
            raise ValueError('搜索组证据不匹配')
        failures=[r for r in runs if r.status!='completed']
        if not failures or not any(r.error in changed_reasons for r in failures) or any(
                r.status!='partial_failed' or r.error not in changed_reasons|{'cancelled_after_batch_stop'} for r in failures):
            raise ValueError('停止原因包含其他异常，禁止转入下一搜索组')
        blocked={'access_restriction_stop','login_required','login_or_access_restriction_stop','pagination_metadata_mismatch'}
        restriction=db.scalar(select(RawRequest.id).join(CollectionRun).where(
            CollectionRun.config['campaign_id'].as_string()==state['id'],
            RawRequest.failure_reason.in_(blocked)).limit(1))
        if restriction:
            raise ValueError('本任务历史存在访问限制或分页异常，不能换搜索组继续')
    group=plan()[state['next_search']:state['next_search']+4]
    if group!=state.get('current_searches'):
        raise ValueError('搜索计划发生变化，需人工核查')
    return state,group,len(failures)


def continue_after_changed_group():
    state,group,failed_count=validate_changed_group()
    state['abandoned_groups']=state.get('abandoned_groups',[])+[{
        'batch_id':state['last_batch_id'],'reason':state['reason'],
        'at':datetime.now(timezone.utc).isoformat(),'searches':group,'search_count':failed_count,
        'group_size':len(group),
        'note':'管理员确认结束不稳定搜索组，历史成功页与失败证据保留；不计为完成'}]
    state['next_search']+=len(group)
    state.update(status='paused',reason='changed_group_closed_by_admin',current_searches=[])
    save(state)
    run_campaign(True)
