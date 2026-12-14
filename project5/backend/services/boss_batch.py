"""Up to four independent searches; shared pacing and coordinator-only writes."""
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import select, func
from backend.database import Session
from backend.models import Source, Job, CollectionRun, ImportRun, RawRequest, RawRecord, now
from backend.services import boss_research
from backend.services.boss_adapter import BossResponseError
from backend.services.boss_concurrent import StartGate
from backend.services.boss_scroll import browser_stream
from backend.services.evidence import new_run_id
from backend.services.locking import exclusive_work


def collect_batch(searches, workers=4, stream=None, target_jobs=None, campaign_id=None, shared_gate=None,
                  resume_batch=None):
    if not 1 <= len(searches) <= 4 or not 1 <= workers <= 4:
        raise ValueError('每批1至4组搜索，并发上限4')
    reader = boss_research._vendor()
    resolved = []
    for search in searches:
        entered = search.get('keyword', '').strip()
        city_input = search.get('city', '').strip()
        pages = search.get('max_pages', 1)
        if len(entered) > 80 or len(city_input) > 40 or not 1 <= pages <= 100:
            raise ValueError('搜索条件或页数超出范围')
        city_name, city_code = reader.resolve_city(city_input)
        keyword = entered or (city_name or city_input)
        resolved.append(dict(keyword=keyword, input_keyword=entered, city=city_name,
            city_code=city_code, keyword_from_city=bool(not entered and city_input), max_pages=pages))
    if len({(s['keyword'], s['city_code']) for s in resolved}) != len(resolved):
        raise ValueError('请勿重复添加相同搜索条件')
    stream = stream or browser_stream
    batch_id = resume_batch or new_run_id()
    stop = threading.Event()
    gate = shared_gate or StartGate(12)
    pending = queue.Queue(maxsize=4)
    consumer_alive = threading.Event()
    consumer_alive.set()
    failed = {}
    with exclusive_work():
        with Session.begin() as db:
            source = db.scalar(select(Source).where(Source.name == boss_research.SOURCE_NAME))
            if source is None:
                source = Source(name=boss_research.SOURCE_NAME, base_url='https://www.zhipin.com',
                    description='人工登录浏览器，独立搜索任务，仅保存安全字段')
                db.add(source); db.flush()
            before = db.scalar(select(func.count()).select_from(Job).where(Job.source_id == source.id))
            for search in resolved:
                if resume_batch:
                    old = db.scalar(select(CollectionRun).where(
                        CollectionRun.config['batch_id'].as_string()==resume_batch,
                        CollectionRun.config['keyword'].as_string()==search['keyword'],
                        CollectionRun.config['city_code'].as_string()==search['city_code']))
                    if old is None or old.config.get('campaign_id') != campaign_id:
                        raise ValueError('恢复批次与原搜索不匹配')
                    search['run_id'] = old.id
                    search['start_page'] = old.success_pages+1
                    search['already_completed'] = old.status=='completed'
                    previous = {}
                    for page_no,job_id in db.execute(select(RawRequest.page,RawRecord.source_job_id)
                            .join(RawRecord,RawRecord.raw_request_id==RawRequest.id).where(
                                RawRequest.collection_run_id==old.id,RawRequest.success==True)):
                        previous.setdefault(page_no,[]).append(job_id)
                    if set(previous) != set(range(1,search['start_page'])):
                        raise ValueError('历史成功页不连续，不能自动恢复')
                    search['previous_ids'] = previous
                    cfg=dict(old.config)
                    cfg['recovery_history'] = cfg.get('recovery_history',[])+[
                        {'at':now().isoformat(),'status':old.status,'error':old.error,
                         'next_page':search['start_page']}]
                    old.config=cfg
                    if not search['already_completed']:
                        old.status='running';old.error=None;old.ended_at=None
                        imp=db.get(ImportRun,old.config['import_run_id'])
                        imp.status='running';imp.error=None;imp.ended_at=None
                    continue
                run_id, import_id = new_run_id(), new_run_id()
                search['run_id'] = run_id
                config = {**search, 'mode':'boss_research', 'batch_id':batch_id,
                    'campaign_id':campaign_id,
                    'import_run_id':import_id, 'concurrency':workers, 'pagination_mode':'independent_searches',
                    'start_interval_seconds':12, 'cdp_port':9222,
                    'request_url_kind':'logical_page_reference_not_actual_http_url',
                    'search_page_url':reader.build_search_url(search['keyword'],search['city_code'],1,{})}
                db.add(CollectionRun(id=run_id, source_id=source.id, status='running',
                    total_pages=search['max_pages'], success_pages=0, failed_pages=0,
                    processed_pages=0, raw_record_count=0, config=config))
                db.add(ImportRun(id=import_id, collection_run_id=run_id, status='running',
                    before_job_count=before, after_job_count=before))

        def emit(item):
            while consumer_alive.is_set():
                try:
                    pending.put(item,timeout=.1)
                    return True
                except queue.Full:
                    pass
            return False

        def producer(search):
            next_page = search.get('start_page',1)
            try:
                if search.get('already_completed'):
                    return
                resume_args = {'start_page':next_page,'previous_ids':search['previous_ids']} if resume_batch else {}
                for page, payload, elapsed in stream(reader, search['keyword'], search['city_code'],
                        search['max_pages'], 9222, stop, shared_gate=gate, **resume_args):
                    next_page = page + 1
                    if not emit(('page', search['run_id'], page, payload, elapsed)):
                        return
            except Exception as exc:
                stop.set()
                reason = str(exc)[:100] if isinstance(exc, BossResponseError) else type(exc).__name__
                emit(('error', search['run_id'], next_page, reason))
            finally:
                emit(('done', search['run_id']))

        def failure(run_id, page, reason):
            failed[run_id] = reason
            stop.set()
            with Session.begin() as db:
                run = db.get(CollectionRun, run_id)
                if not db.scalar(select(RawRequest.id).where(RawRequest.collection_run_id==run_id,
                        RawRequest.page==page,RawRequest.success==True)):
                    attempts=db.scalar(select(func.count()).select_from(RawRequest).where(
                        RawRequest.collection_run_id==run_id,RawRequest.page==page))
                    db.add(RawRequest(collection_run_id=run_id, page=page,
                        request_url=run.config['search_page_url'].replace('page=1',f'page={page}'),
                        collected_at=now(), http_status=None, elapsed_ms=0, response_size=0,
                        record_count=0, success=False, failure_reason=reason, retry_count=attempts,
                        evidence_kind='cdp_failure_no_http_metrics'))
                    run.failed_pages += 1
                    run.processed_pages += 1

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='boss-search') as pool:
            futures = [pool.submit(producer, search) for search in resolved]
            finished = 0
            try:
                while finished < len(resolved):
                    item = pending.get()
                    kind, run_id = item[:2]
                    if kind == 'done':
                        finished += 1
                    elif kind == 'error':
                        failure(run_id, item[2], item[3])
                    elif run_id not in failed:
                        try:
                            boss_research._save_page(run_id, item[2], item[3], item[4])
                            if target_jobs is not None:
                                with Session() as db:
                                    count = db.scalar(select(func.count()).select_from(Job).where(Job.source_id==source.id))
                                if count >= target_jobs:
                                    stop.set()
                        except Exception as exc:
                            reason = str(exc)[:100] if isinstance(exc, BossResponseError) else type(exc).__name__
                            failure(run_id, item[2], reason)
            except Exception:
                stop.set()
                raise
            finally:
                consumer_alive.clear()
            for future in futures:
                future.result()
        with Session.begin() as db:
            after = db.scalar(select(func.count()).select_from(Job).where(Job.source_id==source.id))
            for search in resolved:
                run = db.get(CollectionRun, search['run_id'])
                complete = (run.success_pages == run.total_pages or run.config.get('source_exhausted')
                    or (target_jobs is not None and after >= target_jobs))
                run.status = 'completed' if complete and run.id not in failed else 'partial_failed'
                run.error = failed.get(run.id) or (None if complete else 'cancelled_after_batch_stop')
                run.ended_at = now()
                imp = db.get(ImportRun, run.config['import_run_id'])
                imp.after_job_count = after
                imp.status = 'completed' if run.status=='completed' else 'partial_failed'
                imp.error = run.error
                imp.ended_at = now()
    return batch_id
