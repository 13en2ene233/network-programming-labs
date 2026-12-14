"""Load existing redacted MOHRSS evidence only. This module has no HTTP client."""
import hashlib
import json
from datetime import datetime,timedelta
from sqlalchemy import select,func
from backend.config import ROOT,RAW_DIR
from backend.database import Session
from backend.models import Source,CollectionRun,RawRequest,RawRecord,Job
from backend.services.locking import exclusive_work
from backend.services.mohrss import SOURCE_NAME

SAMPLE_DIR=ROOT/'data/source_test/mohrss/20260918_151355'
RUN_ID='mohrss_snapshot_20260918_60'

def load_samples():
    with exclusive_work():
        logs=json.loads((SAMPLE_DIR/'requests.json').read_text(encoding='utf-8'))
        observations=json.loads((SAMPLE_DIR/'observations.json').read_text(encoding='utf-8'))
        batches=[]
        for page in (1,2,3):
            path=SAMPLE_DIR/f'list_{page}.safe.json'
            body=path.read_bytes(); rows=json.loads(body)
            log=next(x for x in logs if x['name']==f'list_{page}')
            if len(rows)!=log['parsed_count'] or log['status']!=200:
                raise ValueError('本地快照与历史日志不一致')
            batches.append((page,body,rows,log))
        ids=[str(r['acb200']) for _,_,rows,_ in batches for r in rows]
        if len(ids)!=60 or len(set(ids))!=60:
            raise ValueError('本阶段要求固定60条唯一真实样本')
        with Session.begin() as db:
            source=db.scalar(select(Source).where(Source.name==SOURCE_NAME))
            if source is None:
                source=Source(name=SOURCE_NAME,base_url='http://job.mohrss.gov.cn',description='中国公共招聘网；2026-09-18本地脱敏快照；本阶段禁止联网采集')
                db.add(source);db.flush()
            existing=db.get(CollectionRun,RUN_ID)
            if existing:
                count=db.scalar(select(func.count()).select_from(RawRecord).join(RawRequest).where(RawRequest.collection_run_id==RUN_ID))
                if count!=60:
                    raise ValueError('已登记快照记录数异常，请检查证据')
                for page,body,_,_ in batches:
                    request=db.scalar(select(RawRequest).where(RawRequest.collection_run_id==RUN_ID,RawRequest.page==page))
                    if request.artifact_hash!=hashlib.sha256(body).hexdigest():
                        raise ValueError('本地样本已变化，不允许悄悄覆盖历史证据')
                return RUN_ID
            starts=[datetime.fromisoformat(log['requested_at']).replace(tzinfo=None) for _,_,_,log in batches]
            db.add(CollectionRun(id=RUN_ID,source_id=source.id,status='completed',started_at=starts[0],
                ended_at=starts[-1]+timedelta(milliseconds=batches[-1][3]['elapsed_ms']),
                total_pages=3,processed_pages=3,success_pages=3,failed_pages=0,raw_record_count=len(ids),
                config={'mode':'offline_snapshot','endpoint_url':'http://job.mohrss.gov.cn/cjobs/jobinfolist/listJobinfolist',
                        'snapshot_date':'2026-09-18','declared_total':observations['browser_list']['total_displayed'],
                        'network_enabled':False,'evidence_note':'复用历史HTTP请求元数据；保存文件为脱敏字段快照，非完整原始响应'}))
            db.flush()
            folder=RAW_DIR/RUN_ID;folder.mkdir(parents=True,exist_ok=True)
            for page,body,rows,log in batches:
                path=folder/f'page_{page:03}.safe.json'
                if path.exists() and path.read_bytes()!=body:
                    raise ValueError('证据文件已存在且内容不同')
                if not path.exists():
                    path.write_bytes(body)
                request=RawRequest(collection_run_id=RUN_ID,page=page,request_url=log['url'],
                    collected_at=datetime.fromisoformat(log['requested_at']).replace(tzinfo=None),
                    http_status=log['status'],elapsed_ms=log['elapsed_ms'],response_size=log['response_size'],
                    record_count=len(rows),response_hash=log['sha256'],raw_file_path=str(path),
                    success=True,failure_reason=None,retry_count=0,retry_exhausted=False,
                    evidence_kind='redacted_snapshot',artifact_hash=hashlib.sha256(body).hexdigest())
                db.add(request);db.flush()
                for ordinal,row in enumerate(rows,1):
                    digest=hashlib.sha256(json.dumps(row,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
                    db.add(RawRecord(raw_request_id=request.id,ordinal=ordinal,source_job_id=str(row['acb200']),raw_json=row,content_hash=digest))
        return RUN_ID

def source_status(db):
    source=db.scalar(select(Source).where(Source.name==SOURCE_NAME))
    run=db.get(CollectionRun,RUN_ID)
    count=0 if source is None else db.scalar(select(func.count()).select_from(RawRecord).join(RawRequest).join(CollectionRun).where(CollectionRun.source_id==source.id))
    jobs=0 if source is None else db.scalar(select(func.count()).select_from(Job).where(Job.source_id==source.id))
    latest=None if source is None else db.scalar(select(CollectionRun).where(CollectionRun.source_id==source.id,
        CollectionRun.config['mode'].as_string().in_(['mohrss_stage3b2','mohrss_depth_diagnostic','mohrss_unique_campaign'])).order_by(CollectionRun.started_at.desc()).limit(1))
    declaration=latest.config.get('latest_site_totalcount') if latest else None
    return {'name':'中国公共招聘网','domain':'job.mohrss.gov.cn','network_enabled':bool(latest and latest.config.get('network_enabled')),
            'declared_total':declaration if declaration is not None else run.config.get('declared_total') if run else None,
            'snapshot_date':str(latest.started_at.date()) if latest and declaration is not None else run.config.get('snapshot_date') if run else None,
            'local_raw_count':count,'local_job_count':jobs,'run_id':latest.id if latest else run.id if run else None,
            'phase_note':('真实来源受控批次 · '+latest.status+' · '+('当前范围内串行采集' if latest.config.get('network_enabled') else '等待管理员确认或审核')) if latest else '本地真实样本 · 等待受控范围确认'}
