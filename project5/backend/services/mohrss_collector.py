"""Bounded serial collector with database checkpoints and explicit manual resume."""
import hashlib
import json
import time
import uuid
import traceback
from pathlib import Path
import httpx
from sqlalchemy import select
from backend.config import RAW_DIR
from backend.database import Session
from backend.models import Source,CollectionRun,RawRequest,RawRecord,now
from backend.services.locking import exclusive_work
from backend.services.mohrss_adapter import ENDPOINT,parse,restricted,inspect_page,job_id,digest
from backend.services.page_history import PageHistory
from backend.services.mohrss_live_scope import check_scope

def collect(run_id=None, max_pages=50, interval=2.0, stop_after=None, transport=None):
    # Stage3A cannot make live requests. Large simulations must also use an
    # isolated SQLite database, never the real MySQL source or job tables.
    live=transport is None and run_id is not None
    permit=check_scope(run_id) if live else None
    if not live and not isinstance(transport,httpx.MockTransport):
        raise ValueError('Stage 3A禁止真实联网采集，仅允许离线MockTransport测试')
    with Session() as test_db:
        bind=test_db.get_bind()
        mysql_test=bind.dialect.name=='mysql' and str(bind.url.database).startswith('joblens_stage3b1_test_')
        if live and (bind.dialect.name!='mysql' or mysql_test):
            raise ValueError('受控真实批次必须使用正式MySQL来源')
        if not live and bind.dialect.name!='sqlite' and not mysql_test:
            raise ValueError('模拟采集只能使用独立SQLite测试库或Stage3B1 MySQL测试库')
        source_name='mohrss_test' if mysql_test else 'mohrss'
    if not 1<=max_pages<=5000 or interval<2: raise ValueError('离线模拟最多5000页，请求后至少等待2秒')
    with exclusive_work():
        with Session.begin() as db:
            if run_id:
                run=db.get(CollectionRun,run_id)
                expected_mode='mohrss_stage3b2' if live else 'mohrss_stage2'
                if not run or run.config.get('mode')!=expected_mode: raise ValueError('批次模式不匹配')
                if db.get(Source,run.source_id).name!=source_name: raise ValueError('测试来源不匹配')
                if run.config.get('blocked'): raise ValueError('此批次因限制或异常已停止，不允许续采')
                if run.status=='completed': return run.id
                max_pages=run.config['max_pages']; interval=run.config['interval_seconds']
                if live and (max_pages!=500 or interval<2 or run.config.get('endpoint_url')!=ENDPOINT):
                    raise ValueError('受控批次配置无效')
            else:
                source=db.scalar(select(Source).where(Source.name==source_name))
                if not source: raise ValueError('请先完成Stage1')
                # A restriction cannot be bypassed by creating a fresh run.
                blocked=db.scalars(select(CollectionRun).where(CollectionRun.source_id==source.id)).all()
                if any(r.config.get('mode')=='mohrss_stage2' and r.config.get('blocked') for r in blocked):
                    raise ValueError('已有访问限制或分页异常批次；须人工核实后再决定是否继续')
                run_id='mohrss_s2_'+now().strftime('%Y%m%d_%H%M%S')+'_'+uuid.uuid4().hex[:6]
                run=CollectionRun(id=run_id,source_id=source.id,total_pages=max_pages,config={
                    'mode':'mohrss_stage2','endpoint_url':ENDPOINT,'max_pages':max_pages,'max_records':max_pages*20,
                    'interval_seconds':interval,'concurrency':1,'page_size':20,'network_enabled':False,'simulation_only':True,'test_data':True,
                    'description_policy':'safe_list_unverified',
                    'evidence_note':'列表HTTP响应摘要及脱敏字段快照；不访问详情页；授权边界待确认',
                    'pages':{},'sessions':[]})
                db.add(run)
            run.status='running';run.ended_at=None;run.error=None
        start=time.monotonic(); session_start=now().isoformat()
        print(json.dumps({'run_id':run_id,'event':'started'},ensure_ascii=False),flush=True)
        history=PageHistory(); fetched=0; effective_pages=max_pages
        with Session() as db:
            requests=list(db.scalars(select(RawRequest).where(RawRequest.collection_run_id==run_id,RawRequest.success==True).order_by(RawRequest.page)))
            accepted={r.page for r in requests}
            if live:
                existing_run=db.get(CollectionRun,run_id)
                effective_pages=min(max_pages,existing_run.config.get('effective_page_cap',max_pages))
            for req in requests:
                rows=list(db.scalars(select(RawRecord).where(RawRecord.raw_request_id==req.id).order_by(RawRecord.ordinal)))
                history.add(req.page,[r.raw_json for r in rows])
        resumed_pages=len(accepted)
        try:
            # Also space requests across process restarts.
            time.sleep(interval)
            for page in range(1,max_pages+1):
                if page in accepted: continue
                if live:
                    if page>effective_pages or page>permit['stage_ceiling']: break
                    permit=check_scope(run_id,page)
                with Session.begin() as db:
                    attempts=list(db.scalars(select(RawRequest).where(RawRequest.collection_run_id==run_id,RawRequest.page==page)))
                    if len(attempts)>=3: raise ValueError('该页已达到3次人工启动尝试上限')
                    req=RawRequest(collection_run_id=run_id,page=page,request_url=f'{ENDPOINT}?pageNo={page}',
                        collected_at=now(),elapsed_ms=0,response_size=0,record_count=0,success=False,
                        failure_reason='interrupted_before_commit',retry_count=len(attempts),evidence_kind='redacted_snapshot')
                    db.add(req);db.flush(); req_id=req.id;url=req.request_url
                started=time.perf_counter(); status=None; body=b''; rows=[]; metadata={}; metrics={}; reason=None
                diagnostic={'phase':'connect_or_headers','response_complete':False,'timeout_seconds':{'connect':25,'read':25,'write':25,'pool':25},'client_lifecycle':'new_client_per_page_no_cookie_reuse'}
                try:
                    # New client deliberately avoids cookie reuse and redirects.
                    with httpx.Client(timeout=25,trust_env=False,follow_redirects=False,transport=transport) as client:
                        with client.stream('GET',url) as response:
                            status=response.status_code;diagnostic['phase']='read_body'
                            for chunk in response.iter_bytes():body+=chunk
                            diagnostic['response_complete']=True
                    diagnostic['phase']='parse'
                    elapsed=(time.perf_counter()-started)*1000
                    html=body.decode('utf-8',errors='replace')
                    if restricted(status,html): reason='access_restriction_stop'
                    elif status!=200: reason=f'http_{status}'
                    else:
                        rows,metadata=parse(html)
                        if live:
                            try:
                                observed_page=int(metadata['pageNo']);observed_total=int(metadata['totalpages'])
                                declared_count=int(metadata['totalcount'])
                                if observed_page!=page or observed_total<1 or declared_count<0 or page>observed_total:
                                    reason='pagination_metadata_mismatch'
                                else: effective_pages=min(effective_pages,observed_total)
                            except (KeyError,TypeError,ValueError): reason='pagination_metadata_missing'
                        metadata['description_nonempty']=sum(bool(r.get('acb22a')) for r in rows)
                        metadata['description_missing']=len(rows)-metadata['description_nonempty']
                        metadata['description_policy']='safe_list_unverified'
                        metrics,page_reason=history.inspect(rows)
                        reason=reason or page_reason
                        if history.raw_count+len(rows)>max_pages*20: reason='record_cap_exceeded'
                except httpx.HTTPError as exc:
                    elapsed=(time.perf_counter()-started)*1000;reason=type(exc).__name__
                    diagnostic['exception_type']=reason
                    diagnostic['cause_type']=type(exc.__cause__).__name__ if exc.__cause__ else None
                    # Exception messages / response bodies may contain private server data.
                    diagnostic['stack']=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name} for f in traceback.extract_tb(exc.__traceback__)]
                except ValueError as exc:
                    elapsed=(time.perf_counter()-started)*1000;reason=str(exc)
                folder=RAW_DIR/run_id;folder.mkdir(parents=True,exist_ok=True)
                path=folder/f'page_{page:03}_attempt_{len(attempts):02}.safe.json'
                artifact=json.dumps(rows,ensure_ascii=False,indent=2).encode()
                # Exclusive create: even an orphaned evidence file is never overwritten.
                with path.open('xb') as out: out.write(artifact)
                # Small per-attempt metadata sidecar, not an ever-growing run JSON.
                metadata_path=path.with_suffix('.meta.json')
                with metadata_path.open('x',encoding='utf-8') as out:
                    json.dump({'page':page,'metrics':metrics,'metadata':metadata,'reason':reason,'diagnostic':diagnostic,
                        'status':status,'request_url':url,'method':'GET','cookie_sent':False,
                        'response_hash':hashlib.sha256(body).hexdigest() if body else None,
                        'response_size':len(body),'elapsed_ms':elapsed},out,ensure_ascii=False,indent=2)
                with Session.begin() as db:
                    req=db.get(RawRequest,req_id);run=db.get(CollectionRun,run_id)
                    req.http_status=status;req.elapsed_ms=elapsed;req.response_size=len(body)
                    req.response_hash=hashlib.sha256(body).hexdigest() if body else None
                    req.record_count=len(rows);req.raw_file_path=str(path);req.artifact_hash=hashlib.sha256(artifact).hexdigest()
                    req.success=reason is None;req.failure_reason=reason
                    if reason is None:
                        for ordinal,row in enumerate(rows,1):
                            db.add(RawRecord(raw_request_id=req_id,ordinal=ordinal,source_job_id=job_id(row) or None,
                                raw_json=row,content_hash=digest(row)))
                    cfg=dict(run.config)
                    if live and reason is None:
                        cfg['observed_total_pages']=int(metadata['totalpages'])
                        cfg['effective_page_cap']=effective_pages
                        cfg['latest_site_totalcount']=int(metadata['totalcount'])
                        cfg.setdefault('first_site_totalcount',int(metadata['totalcount']))
                    cfg.update(last_page_evidence=str(metadata_path),next_page=page if reason else page+1,
                        blocked=(live and reason is not None) or reason in ('access_restriction_stop','repeated_page_stop','page_size_exceeded','record_cap_exceeded','empty_page','parse_failure','unexpected_field_type') or (status is not None and 300<=status<400))
                    run.config=cfg;run.success_pages=len(accepted)+(1 if reason is None else 0);run.raw_record_count=history.raw_count+(len(rows) if reason is None else 0)
                    run.failed_pages=1 if reason else 0;run.processed_pages=run.success_pages+run.failed_pages
                    run.error=reason
                if reason is None:
                    history.add(page,rows);accepted.add(page)
                fetched+=1
                print(json.dumps({'page':page,'status':status,'parsed':len(rows),'elapsed_ms':round(elapsed,2),'reason':reason},ensure_ascii=False),flush=True)
                # No automatic retry, including on HTTP 503 or timeout.
                if reason: break
                time.sleep(interval)
                if stop_after and fetched>=stop_after: break
        finally:
            with Session.begin() as db:
                run=db.get(CollectionRun,run_id);cfg=dict(run.config)
                cfg['sessions']=[*cfg.get('sessions',[]),{'started_at':session_start,'ended_at':now().isoformat(),'elapsed_seconds':time.monotonic()-start}]
                run.config=cfg;run.ended_at=now()
                all_requests=list(db.scalars(select(RawRequest).where(RawRequest.collection_run_id==run_id)))
                requested_pages={r.page for r in all_requests}
                run.failed_pages=len({r.page for r in all_requests if not r.success}-accepted)
                run.processed_pages=len(accepted)+run.failed_pages
                run.config={**run.config,'completeness':{
                    'target_pages':max_pages,'requested_pages':len(requested_pages),'attempt_count':len(all_requests),
                    'successful_pages':len(accepted),'failed_pages':run.failed_pages,
                    'not_requested_pages':max_pages-len(requested_pages),'resumed_skipped_pages':resumed_pages,
                    'raw_records':history.raw_count,'unique_job_ids':len(history.seen_ids),'duplicate_ids':history.duplicate_ids}}
                run.status='completed' if len(accepted)==effective_pages else ('paused' if live and not run.error else 'partial_failed' if accepted else 'failed')
        return run_id
