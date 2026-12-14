"""Formal unique-target collector extension; shares adapter, evidence and ETL conventions."""
import asyncio,json,time,hashlib,math
from sqlalchemy import select,func
import httpx
from backend.database import Session
from backend.config import RAW_DIR
from backend.models import Job,CollectionRun,RawRequest,RawRecord,Source,now
from backend.services.mohrss_adapter import ENDPOINT,digest,job_id
from backend.services.mohrss_fetch import fetch_page_async
from backend.services.mohrss_campaign_scope import check
from backend.services.mohrss_progress import progress,should_pause
from backend.services.page_history import PageHistory
from backend.services.locking import exclusive_work

class OperatorPaused(Exception):
    pass


def _cancelled(page):
    return [],{'page':page,'request_url':f'{ENDPOINT}?pageNo={page}',
        'requested_at':now().isoformat(),'method':'GET','cookie_sent':False,
        'http_status':None,'elapsed_ms':0,'response_size':0,'response_hash':None,
        'metadata':{},'diagnostic':{'phase':'cancelled_after_stop','response_complete':False},
        'parsed_count':0,'unique_ids':0,'failure_reason':'cancelled_after_stop'}


async def _fetch_batch(pages, register, transport, concurrency, interval, next_start):
    """At most five in flight; all starts share one low-frequency clock."""
    semaphore=asyncio.Semaphore(concurrency)
    start_lock=asyncio.Lock()
    started={}
    async with httpx.AsyncClient(timeout=25,trust_env=False,follow_redirects=False,
            limits=httpx.Limits(max_connections=concurrency),transport=transport) as client:
        async def one(page):
            nonlocal next_start
            async with semaphore:
                async with start_lock:
                    await asyncio.sleep(max(0,next_start-time.monotonic()))
                    try:reqid,count=register(page)
                    except OperatorPaused:
                        return page,None,None,[],{'failure_reason':'operator_paused'}
                    started[page]=(reqid,count)
                    next_start=time.monotonic()+interval
                rows,result=await fetch_page_async(page,client)
                return page,reqid,count,rows,result
        tasks={page:asyncio.create_task(one(page)) for page in pages}
        for finished in asyncio.as_completed(tasks.values()):
            try:
                _,_,_,rows,result=await finished
            except asyncio.CancelledError:
                continue
            if result['failure_reason']=='operator_paused':
                continue
            if result['failure_reason'] or not rows:
                for task in tasks.values():
                    if not task.done():task.cancel()
                break
        outcomes=await asyncio.gather(*tasks.values(),return_exceptions=True)
    results=[];paused=False
    for page,outcome in zip(pages,outcomes):
        if isinstance(outcome,BaseException):
            if not isinstance(outcome,asyncio.CancelledError):raise outcome
            if page in started:
                reqid,count=started[page];rows,result=_cancelled(page)
                results.append((page,reqid,count,rows,result))
        elif outcome[1] is None:paused=True
        else:results.append(outcome)
    return sorted(results,key=lambda item:item[0]),next_start,paused


def collect_segment(run_id,stop_after=10,transport=None,concurrency=None,interval=None):
    if not 1<=stop_after<=10:raise ValueError('每次分段最多10页')
    live=transport is None
    if not live and not isinstance(transport,httpx.MockTransport):raise ValueError('离线仅允许MockTransport')
    # Production defaults to five bounded in-flight requests, never a burst of starts.
    concurrency=concurrency if concurrency is not None else (5 if live else 1)
    interval=interval if interval is not None else (2.0 if live else 0.0)
    if not 1<=concurrency<=5 or not 0<=interval<=60:raise ValueError('并发上限须为1..5，间隔须为0..60秒')
    if live and interval<2:raise ValueError('正式网站采集请求起始间隔不得少于2秒')
    with exclusive_work():
        with Session() as db:
            if live:permit=check(db,'campaign',run_id)
            elif db.get_bind().dialect.name!='sqlite':raise ValueError('模拟仅允许独立SQLite')
            run=db.get(CollectionRun,run_id)
            if not run or run.config.get('mode')!='mohrss_unique_campaign':raise ValueError('批次模式不匹配')
            if run.config.get('blocked'):raise ValueError('此批次已停止，需人工确认，不能自动恢复')
            sid=run.source_id
            if db.get(Source,sid).name!='mohrss':raise ValueError('非正式来源')
            target=run.config['unique_target'];budget=run.config['max_new_pages']
            if live and (target!=permit['unique_target'] or budget!=permit['max_new_pages']):raise ValueError('阶段范围改变')
            history=PageHistory();accepted=set()
            prior_requests=list(db.scalars(select(RawRequest).join(CollectionRun).where(
                CollectionRun.source_id==sid,RawRequest.success==True).order_by(RawRequest.id)))
            for request in prior_requests:
                rows=list(db.scalars(select(RawRecord.raw_json).where(RawRecord.raw_request_id==request.id)))
                history.add(request.page,rows);accepted.add(request.page)
            known=set(db.scalars(select(Job.source_job_id).where(Job.source_id==sid)))
            known.update(str(r['acb200']).strip() for request in prior_requests if request.collection_run_id==run_id
                for r in db.scalars(select(RawRecord.raw_json).where(RawRecord.raw_request_id==request.id))
                if r.get('acb200') and r.get('aca112'))
            attempts=db.scalar(select(func.count()).select_from(RawRequest).where(
                RawRequest.collection_run_id==run_id))
            site_pages=run.config['observed_total_pages']
        collected=0;reason=None;pause_reason=None;first_failed_page=None
        next_page=1;next_start=0.0
        while next_page<=site_pages:
            if should_pause(len(known),target):pause_reason='unique_target_reached_pending_import';break
            with Session() as db:
                if db.get(CollectionRun,run_id).config.get('pause_requested'):
                    pause_reason='operator_paused';break
            if attempts>=budget:pause_reason='request_budget_reached';break
            if collected>=stop_after:pause_reason='segment_complete';break
            pages=[]
            while next_page<=site_pages and len(pages)<min(concurrency,stop_after-collected,budget-attempts,
                    max(1,math.ceil((target-len(known))/20))):
                if next_page not in accepted:pages.append(next_page)
                next_page+=1
            if not pages:continue
            def register(page):
                with Session.begin() as db:
                    if db.get(CollectionRun,run_id).config.get('pause_requested'):
                        raise OperatorPaused()
                    if live:check(db,'campaign',run_id,page)
                    count=db.scalar(select(func.count()).select_from(RawRequest).where(
                        RawRequest.collection_run_id==run_id,RawRequest.page==page))
                    req=RawRequest(collection_run_id=run_id,page=page,request_url=f'{ENDPOINT}?pageNo={page}',
                        collected_at=now(),elapsed_ms=0,response_size=0,record_count=0,success=False,
                        failure_reason='interrupted_before_commit',retry_count=count,evidence_kind='redacted_snapshot')
                    db.add(req);db.flush();reqid=req.id
                    run=db.get(CollectionRun,run_id);run.status='running'
                    run.config={**run.config,'next_page':page,'concurrency_limit':concurrency,
                        'request_interval_seconds':interval}
                    return reqid,count
            batch,next_start,paused=asyncio.run(_fetch_batch(pages,register,transport,concurrency,interval,next_start))
            fatal=next(((p,r['failure_reason']) for p,_,_,rows,r in batch
                if r['failure_reason'] and r['failure_reason']!='cancelled_after_stop'),None)
            for page,reqid,count,rows,result in batch:
                metrics,anomaly=history.inspect(rows)
                page_reason=result['failure_reason'] or anomaly
                if metrics['empty_ids'] or metrics['empty_titles'] or metrics['within_page_duplicate_ids']:
                    page_reason=page_reason or 'invalid_job_ids_or_titles'
                if first_failed_page is not None and page>first_failed_page and page_reason is None:
                    page_reason='stopped_after_prior_anomaly'
                if page_reason and first_failed_page is None:first_failed_page=page
                if page_reason and (reason is None or reason in ('cancelled_after_stop','stopped_after_prior_anomaly')):
                    reason=fatal[1] if fatal and page_reason=='cancelled_after_stop' else page_reason
                result.update(metrics=metrics,failure_reason=page_reason,success=page_reason is None)
                folder=RAW_DIR/run_id;folder.mkdir(exist_ok=True,parents=True)
                path=folder/f'page_{page:05}_attempt_{count:02}.safe.json'
                artifact=json.dumps(rows,ensure_ascii=False,indent=2).encode()
                with path.open('xb') as f:f.write(artifact)
                with path.with_suffix('.meta.json').open('x',encoding='utf-8') as f:
                    json.dump(result,f,ensure_ascii=False,indent=2)
                with Session.begin() as db:
                    req=db.get(RawRequest,reqid)
                    for key in ('http_status','elapsed_ms','response_size','response_hash'):
                        setattr(req,key,result[key])
                    req.record_count=len(rows);req.success=page_reason is None
                    req.failure_reason=page_reason;req.raw_file_path=str(path)
                    req.artifact_hash=hashlib.sha256(artifact).hexdigest()
                    if req.success:
                        for n,row in enumerate(rows,1):db.add(RawRecord(raw_request_id=reqid,ordinal=n,
                            source_job_id=job_id(row),raw_json=row,content_hash=digest(row)))
                        known.update(job_id(r) for r in rows)
                    run=db.get(CollectionRun,run_id)
                    run.processed_pages=(run.processed_pages or 0)+1
                    run.success_pages=(run.success_pages or 0)+int(req.success)
                    run.failed_pages=(run.failed_pages or 0)+int(not req.success)
                    run.raw_record_count=(run.raw_record_count or 0)+(len(rows) if req.success else 0)
                    run.error=reason
                    if req.success:site_pages=min(site_pages,int(result['metadata']['totalpages']))
                    run.config={**run.config,'blocked':bool(reason),
                        'next_page':first_failed_page if reason else page+1,
                        'observed_total_pages':site_pages,
                        'latest_site_totalcount':result['metadata'].get('totalcount') if req.success else run.config.get('latest_site_totalcount'),
                        'prospective_unique_ids':len(known),'network_enabled':not bool(reason)}
                print(json.dumps({'page':page,'success':page_reason is None,'reason':page_reason,
                    'prospective_unique_jobs':len(known)},ensure_ascii=False),flush=True)
                collected+=1;attempts+=1
                if not page_reason:history.add(page,rows);accepted.add(page)
            if reason:break
            if paused:pause_reason='operator_paused';break
        with Session.begin() as db:
            run=db.get(CollectionRun,run_id)
            run.status='partial_failed' if reason else 'paused';run.ended_at=now()
            run.config={**run.config,'pause_reason':reason or pause_reason or 'website_pages_exhausted'}
            current=progress(db,run_id)
        print(json.dumps({'event':'segment_progress',**current},ensure_ascii=False),flush=True)
        return {'run_id':run_id,'reason':reason,'pause_reason':pause_reason,
            'collected_pages':collected,'prospective_unique_jobs':len(known)}
