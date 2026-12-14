"""One manually confirmed retry for a complete, empty zero-total response only."""
import hashlib,json
from pathlib import Path
from sqlalchemy import select,func,or_
from backend.models import RawRequest

def eligible(db,run):
    if run.error!='pagination_metadata_mismatch':return False
    req=db.scalar(select(RawRequest).where(RawRequest.collection_run_id==run.id,
        RawRequest.page==run.config.get('next_page'),
        RawRequest.failure_reason=='pagination_metadata_mismatch').order_by(RawRequest.id.desc()).limit(1))
    if not req or req.success or req.http_status!=200 or req.record_count!=0 or req.failure_reason!=run.error:return False
    # Concurrent followers may have been cancelled or withheld after this page failed.
    # A later success or independent failure requires separate investigation.
    unsafe_followers=db.scalar(select(func.count()).select_from(RawRequest).where(
        RawRequest.collection_run_id==run.id,RawRequest.id>req.id,
        or_(RawRequest.page<=req.page,RawRequest.success==True,
            RawRequest.http_status.in_([401,403,429]),
            ~RawRequest.failure_reason.in_(['cancelled_after_stop','stopped_after_prior_anomaly']))))
    if unsafe_followers:return False
    failures=db.scalar(select(func.count()).select_from(RawRequest).where(RawRequest.collection_run_id==run.id,RawRequest.page==req.page,RawRequest.failure_reason=='pagination_metadata_mismatch'))
    if failures!=1:return False
    try:
        path=Path(req.raw_file_path)
        body=path.read_bytes()
        meta=json.loads(path.with_suffix('.meta.json').read_text(encoding='utf-8'))
        return (hashlib.sha256(body).hexdigest()==req.artifact_hash and json.loads(body)==[]
            and meta.get('response_hash')==req.response_hash and meta.get('failure_reason')==run.error
            and meta.get('http_status')==200 and meta.get('diagnostic',{}).get('response_complete') is True
            and meta.get('metadata',{}).get('pageNo')==str(req.page)
            and all(meta.get('metadata',{}).get(k)=='0' for k in ('pagecount','totalcount','totalpages'))
            and not any(a.get('empty_recovery_page')==req.page for a in run.config.get('admin_confirmations',[])))
    except (OSError,ValueError,TypeError):return False
