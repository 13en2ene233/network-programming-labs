from fastapi import HTTPException
from urllib.parse import urlsplit
from backend.models import RawRecord,RawRequest,CollectionRun,Source
from sqlalchemy.orm import object_session
from backend.services.privacy import display_guard,raw_revision,artifact_revision,revision_info


def row_dict(row):
    data={column.name:getattr(row,column.name) for column in row.__table__.columns}
    db=object_session(row)
    if db is not None and isinstance(row,RawRecord):
        revision=raw_revision(db,row.id)
        if revision:
            data.update(raw_json=revision.safe_json,content_hash=revision.revised_hash,
                        privacy_revision=revision_info(revision),evidence_view='redacted_revision')
    if db is not None and isinstance(row,RawRequest) and row.raw_file_path:
        revision=artifact_revision(db,row.raw_file_path)
        if revision:
            data.update(raw_file_path=revision.revised_path,artifact_hash=revision.revised_hash,
                        privacy_revision=revision_info(revision),evidence_kind='redacted_revision')
    guarded=display_guard(data)
    if guarded!=data:
        guarded['privacy_display']='withheld_pending_review'
        guarded['privacy_note']='风险字段暂不展示；原始摘要属于受限原记录，不是当前删减视图摘要'
    return guarded


def raw_trace(db,raw_id):
    raw=db.get(RawRecord,raw_id)
    if raw is None:
        raise HTTPException(404,'原始记录不存在')
    request=db.get(RawRequest,raw.raw_request_id)
    run=db.get(CollectionRun,request.collection_run_id)
    source=db.get(Source,run.source_id)
    original_url=None
    if source.name == 'arbeitnow':
        value=raw.raw_json.get('url')
        if isinstance(value,str):
            parsed=urlsplit(value)
            if parsed.scheme=='https' and parsed.netloc=='www.arbeitnow.com':
                original_url=value
    if source.name == 'ncss':
        from backend.services.ncss import original_url as ncss_url
        original_url=ncss_url(raw.raw_json)
    if source.name == 'mohrss' and str(raw.source_job_id).isdigit():
        original_url='http://job.mohrss.gov.cn/cjobs/jobinfolist/cb21/showgw?id='+raw.source_job_id
    if source.name == 'boss_zhipin_research':
        value = raw.raw_json.get('job_url')
        if isinstance(value, str):
            parsed = urlsplit(value)
            if parsed.scheme == 'https' and parsed.netloc == 'www.zhipin.com' and parsed.path.startswith('/job_detail/'):
                original_url = value
    return dict(raw_record=row_dict(raw),raw_request=row_dict(request),
                collection_run=row_dict(run),source=row_dict(source),original_job_url=original_url)
