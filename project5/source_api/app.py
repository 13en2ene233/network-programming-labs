"""独立的学生构造 HTTP 数据源，只绑定本机运行。"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
from pathlib import Path
from fastapi import FastAPI, Query, Request, HTTPException
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from pydantic import BaseModel
import threading
from source_api.editor import EditBody, digest, validate, persist


class FaultSettings(BaseModel):
    enabled: bool


def create_app(records=None, data_path=None):
    storage_path=Path(data_path) if data_path else Path(__file__).parent / 'data/jobs.json'
    edit_lock=threading.Lock()
    @asynccontextmanager
    async def lifespan(app):
        if records is None:
            path = storage_path
            if not path.exists():
                raise RuntimeError('请先执行 python scripts/generate_dataset.py')
            app.state.records = json.loads(path.read_text(encoding='utf-8'))
        else:
            app.state.records = records
        yield

    app = FastAPI(title='JobLens Student Dataset', lifespan=lifespan)
    app.state.faults = False
    app.state.attempts = Counter()

    @app.get('/')
    def info():
        return {'name': 'Student Generated Job Dataset', 'source': 'student_generated_job_dataset',
                'type': '学生构造数据', 'total': len(app.state.records), 'jobs_url': '/jobs',
                'faults_enabled': app.state.faults}

    @app.middleware('http')
    async def protect_source_edits(request:Request, call_next):
        if request.url.path.startswith('/editor') and request.method not in ('GET','HEAD','OPTIONS'):
            origin=request.headers.get('origin')
            if request.headers.get('sec-fetch-site')=='cross-site' or (origin and origin!=str(request.base_url).rstrip('/')):
                return JSONResponse({'detail':'请在本机数据源网站内编辑'},status_code=403)
            if request.client and request.client.host not in ('127.0.0.1','::1','testclient'):
                return JSONResponse({'detail':'编辑功能仅限本机访问'},status_code=403)
        return await call_next(request)

    @app.get('/editor/jobs/{job_id}')
    def editable_job(job_id:str):
        with edit_lock:
            matches=[r for r in app.state.records if r.get('job_id')==job_id]
            if not matches:
                raise HTTPException(404,'没有找到该岗位编号')
            return {'record':matches[0],'content_hash':digest(matches[0]),'copies':len(matches)}

    @app.post('/editor/jobs',status_code=201)
    def add_job(body:EditBody):
        record=validate(body.record)
        with edit_lock:
            if any(r.get('job_id')==record['job_id'] for r in app.state.records):
                raise HTTPException(409,'岗位编号已存在，请使用编辑功能或更换编号')
            updated=[*app.state.records,record]
            persist(storage_path,updated)
            app.state.records=updated
        return {'saved':True,'job_id':record['job_id'],'affected_records':1,'total':len(updated)}

    @app.put('/editor/jobs/{job_id}')
    def edit_job(job_id:str,body:EditBody):
        record=validate(body.record)
        if record['job_id']!=job_id:
            raise HTTPException(422,'编辑已有岗位不能更改岗位编号')
        with edit_lock:
            matches=[r for r in app.state.records if r.get('job_id')==job_id]
            if not matches:
                raise HTTPException(404,'岗位不存在')
            if body.expected_hash!=digest(matches[0]):
                raise HTTPException(409,'记录已被修改，请重新加载后再编辑')
            updated=[record if r.get('job_id')==job_id else r for r in app.state.records]
            persist(storage_path,updated)
            app.state.records=updated
        return {'saved':True,'job_id':job_id,'affected_records':len(matches),'total':len(updated)}

    @app.get('/browse', response_class=HTMLResponse)
    def browse():
        html = (Path(__file__).parent/'browse.html').read_text(encoding='utf-8')
        return html.replace('</head>', '<link rel="stylesheet" href="/source.css?v=design-1"></head>')

    @app.get('/source.css', include_in_schema=False)
    def source_style():
        return FileResponse(Path(__file__).parent/'source.css', media_type='text/css')

    @app.get('/faults')
    def get_faults():
        return {'enabled': app.state.faults,
                'rules': {'2': '首次 503', '3': '首次 429', '4': '首次延迟 3 秒'}}

    @app.post('/faults')
    def set_faults(settings: FaultSettings):
        app.state.faults = settings.enabled
        app.state.attempts.clear()
        return get_faults()

    @app.get('/jobs')
    async def jobs(page: int = Query(1, ge=1), page_size: int = Query(200, ge=1, le=1000)):
        app.state.attempts[page] += 1
        if app.state.faults and app.state.attempts[page] == 1:
            if page == 2:
                return JSONResponse({'error': 'injected_unavailable'}, status_code=503)
            if page == 3:
                return JSONResponse({'error': 'injected_rate_limit'}, status_code=429,
                                    headers={'Retry-After': '1'})
            if page == 4:
                await asyncio.sleep(3)
        start = (page - 1) * page_size
        return {'page': page, 'page_size': page_size, 'total': len(app.state.records),
                'data': app.state.records[start:start + page_size]}

    return app


app = create_app()
