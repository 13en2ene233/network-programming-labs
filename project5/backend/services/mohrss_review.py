"""Explicit offline admission of a failed privacy-only safe snapshot."""
import hashlib,json
from pathlib import Path
from sqlalchemy import select,func
from backend.models import CollectionRun,RawRequest,RawRecord,now
from backend.services.mohrss_adapter import digest,job_id,SAFE
from backend.services.description_gate import isolate_descriptions


def admit_safe_snapshot(db,request_id,note):
    old=db.get(RawRequest,request_id)
    if not note or not old or old.success or old.http_status!=200 or old.failure_reason!='privacy_review_stop':
        raise ValueError('只允许审核已解析成功的描述风险快照')
    run=db.get(CollectionRun,old.collection_run_id)
    for receipt in run.config.get('offline_reviews',[]):
        if receipt['original_request_id']==request_id:return receipt
    path=Path(old.raw_file_path);body=path.read_bytes()
    if hashlib.sha256(body).hexdigest()!=old.artifact_hash:raise ValueError('历史快照摘要不符')
    metadata=json.loads(path.with_suffix('.meta.json').read_text(encoding='utf-8'))
    rows=json.loads(body)
    if metadata['http_status']!=200 or metadata['failure_reason']!='privacy_review_stop' or int(metadata['metadata']['pageNo'])!=old.page:
        raise ValueError('历史请求证据不符')
    if old.response_hash and metadata.get('response_hash')!=old.response_hash:raise ValueError('历史网络响应摘要不符')
    if not 1<=len(rows)<=20 or len(rows)!=old.record_count:raise ValueError('历史记录数不符')
    for row in rows:
        if set(row)-SAFE-{'acb22a','_description','_privacy_withheld'}:raise ValueError('存在未经审核字段')
        if any(isinstance(row.get(k),(dict,list)) for k in SAFE):raise ValueError('基础字段类型不符')
        if not job_id(row) or not row.get('aca112') or not row.get('aab004'):raise ValueError('必要基础字段缺失')
    if len({job_id(r) for r in rows})!=len(rows):raise ValueError('页内重复ID')
    safe=isolate_descriptions(rows)
    revised=path.with_name(path.stem+'.review-v3.json')
    payload=json.dumps(safe,ensure_ascii=False,indent=2).encode('utf-8')
    if revised.exists() and revised.read_bytes()!=payload:raise ValueError('审核文件已存在且不同')
    if not revised.exists():
        with revised.open('xb') as f:f.write(payload)
    retry=db.scalar(select(func.max(RawRequest.retry_count)).where(RawRequest.collection_run_id==run.id,RawRequest.page==old.page))+1
    accepted=RawRequest(collection_run_id=run.id,page=old.page,request_url=old.request_url,collected_at=old.collected_at,
        http_status=old.http_status,elapsed_ms=0,response_size=old.response_size,record_count=len(safe),response_hash=old.response_hash,
        raw_file_path=str(revised),success=True,failure_reason=None,retry_count=retry,evidence_kind='offline_review',
        artifact_hash=hashlib.sha256(payload).hexdigest())
    db.add(accepted);db.flush()
    for ordinal,row in enumerate(safe,1):
        db.add(RawRecord(raw_request_id=accepted.id,ordinal=ordinal,source_job_id=job_id(row),raw_json=row,content_hash=digest(row)))
    receipt={'original_request_id':old.id,'accepted_request_id':accepted.id,'page':old.page,'reviewed_at':now().isoformat(),
        'note':note,'network_requested':False,'original_artifact_hash':old.artifact_hash,'revised_artifact_hash':accepted.artifact_hash,
        'original_response_hash':old.response_hash,'privacy_pending_count':sum(bool(r.get('_privacy_withheld')) for r in safe)}
    receipt_path=revised.with_suffix('.meta.json')
    # A previous DB rollback may leave a file: preserve it as its own attempt.
    if receipt_path.exists():receipt_path=revised.with_name(revised.stem+'.review-'+str(accepted.id)+'-'+now().strftime('%Y%m%d%H%M%S%f')+'.meta.json')
    with receipt_path.open('x',encoding='utf-8') as f:json.dump(receipt,f,ensure_ascii=False,indent=2)
    run.config={**run.config,'offline_reviews':[*run.config.get('offline_reviews',[]),receipt],
        'stop_history':[*run.config.get('stop_history',[]),{'error':run.error,'at':str(run.ended_at),'request_id':old.id}],
        'blocked':False,'next_page':old.page+1,'pause_requested':False}
    run.error=None;run.status='paused'
    run.raw_record_count+=len(safe)
    return receipt
