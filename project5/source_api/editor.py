"""Atomic source-file editing; independent from the JobLens MySQL database."""
import hashlib
import json
import os
import tempfile
from pathlib import Path
from pydantic import BaseModel, Field
from fastapi import HTTPException

class EditBody(BaseModel):
    record: dict
    expected_hash: str | None = None

def digest(record):
    return hashlib.sha256(json.dumps(record,ensure_ascii=False,sort_keys=True).encode()).hexdigest()

def validate(record):
    job_id=record.get('job_id')
    if not isinstance(job_id,str) or not job_id.strip() or len(job_id)>100:
        raise HTTPException(422,'岗位编号必填，最长 100 字符')
    if job_id != job_id.strip():
        raise HTTPException(422,'岗位编号首尾不能有空格')
    for field,limit in [('title',200),('company',200),('city',50),('district',100),('salary',100),('education',50),('experience',50),('publish_date',50),('job_category',100),('description',10000)]:
        value=record.get(field)
        if value is not None and (not isinstance(value,str) or len(value)>limit):
            raise HTTPException(422,f'{field} 必须是文本且不超过 {limit} 字符')
    skills=record.get('skills')
    if skills is not None and (not isinstance(skills,list) or len(skills)>30 or any(not isinstance(s,str) or len(s)>100 for s in skills)):
        raise HTTPException(422,'技能必须是文本列表，最多 30 项')
    if len(json.dumps(record,ensure_ascii=False))>20000:
        raise HTTPException(422,'单条记录过大')
    return {**record,'source':'student_generated_job_dataset'}

def persist(path, records):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,prefix='.jobs-',suffix='.tmp',delete=False) as file:
            temporary=Path(file.name)
            json.dump(records,file,ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary,path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()
