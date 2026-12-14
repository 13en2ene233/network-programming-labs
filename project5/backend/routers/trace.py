from backend.services.queries import public_job
from sqlalchemy import select
import hashlib
import json
from pathlib import Path
from fastapi import APIRouter,Depends,HTTPException
from fastapi.responses import Response
from backend.config import RAW_DIR
from backend.database import get_db
from backend.models import Job,RawRequest,JobRevision
from backend.services.trace import raw_trace,row_dict
from backend.services.privacy import artifact_revision,display_guard

router=APIRouter(tags=['数据追溯'])


@router.get('/api/jobs/{job_id}/revisions')
def job_revisions(job_id:int,page:int=1,db=Depends(get_db)):
    if page<1: raise HTTPException(422,'页码须大于0')
    job=db.scalar(select(Job).where(Job.id==job_id,public_job()))
    if job is None: raise HTTPException(404,'岗位不存在')
    rows=db.scalars(select(JobRevision).where(JobRevision.job_id==job_id).order_by(JobRevision.id).offset((page-1)*20).limit(20))
    return {'page':page,'page_size':20,'items':[row_dict(r) for r in rows]}


@router.get('/api/jobs/{job_id}/raw')
def job_raw(job_id:int,db=Depends(get_db)):
    job=db.scalar(select(Job).where(Job.id==job_id,public_job()))
    if job is None:
        raise HTTPException(404,'岗位不存在')
    return {'job':row_dict(job),**raw_trace(db,job.raw_record_id),
            'description_evidence':raw_trace(db,job.description_raw_record_id) if job.description_raw_record_id else None}


@router.get('/api/trace/requests/{request_id}/file')
def request_file(request_id:int,db=Depends(get_db)):
    request=db.get(RawRequest,request_id)
    if request is None or not request.success or not request.raw_file_path:
        raise HTTPException(404,'该请求没有成功响应文件')
    revision=artifact_revision(db,request.raw_file_path)
    if revision and not revision.revised_path:
        raise HTTPException(403,'该历史文件已隔离，尚无可公开的脱敏版本')
    path=Path(revision.revised_path if revision else request.raw_file_path).resolve()
    if not path.is_relative_to(RAW_DIR.resolve()):
        raise HTTPException(403,'响应文件不在项目原始数据目录中')
    if not path.is_file():
        raise HTTPException(404,'原始文件缺失，请检查数据目录')
    body=path.read_bytes()
    expected=revision.revised_hash if revision else (request.artifact_hash or request.response_hash)
    if hashlib.sha256(body).hexdigest()!=expected:
        raise HTTPException(409,'原始响应摘要校验失败，文件可能已被修改')
    try:
        value=json.loads(body)
        if display_guard(value)!=value: raise HTTPException(403,'描述风险尚未处理，暂不提供此快照')
    except (ValueError,UnicodeError):
        raise HTTPException(403,'尚未验证的快照格式，暂不公开')
    return Response(body,media_type='application/json',headers={'X-Content-SHA256':expected,'X-Evidence-Kind':'redacted_revision' if revision else request.evidence_kind or 'original_response','Cache-Control':'no-store'})
