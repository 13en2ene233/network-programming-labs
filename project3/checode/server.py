import asyncio
import hashlib
import html
import json
import os
import re
import secrets
import time
import uuid
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Depends
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .processors import RULES, build_repair_zip
from .store import Store, Conflict
from .reports import render_report
from .worker_demo import FailureDemo

BASE = Path(__file__).resolve().parents[1]


def load_keys(root):
    path = root / 'keys.json'
    if not path.exists():
        value = {'admin': secrets.token_urlsafe(32), 'worker': secrets.token_urlsafe(32)}
        try:
            with path.open('x', encoding='utf-8') as f: json.dump(value, f)
        except FileExistsError: pass
    return json.loads(path.read_text(encoding='utf-8'))


class Claim(BaseModel):
    worker: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,80}$')
    label: str = Field(min_length=1, max_length=60)


class Lease(BaseModel):
    worker: str = Field(max_length=80)
    attempt: int = Field(ge=1)
    token: str = Field(max_length=100)
    progress: dict = Field(default_factory=dict)


class Finish(Lease):
    result: dict | None = None
    error: str | None = Field(default=None, max_length=1000)
    retryable: bool = False


def create_app(data_dir=None, lease=None):
    store = Store(data_dir or os.environ.get('CHECODE_DATA', BASE / 'data'),
                  lease=float(lease or os.environ.get('CHECODE_LEASE', '15')))
    keys = load_keys(store.root)
    demos = {
        'worker': FailureDemo(BASE, '--worker-exit-only', 'real_worker_process_killed'),
        'coordinator': FailureDemo(BASE, '--coordinator-restart-only', 'coordinator_process_restart'),
    }

    @asynccontextmanager
    async def lifespan(app):
        async def scan():
            while True:
                await asyncio.to_thread(store.expire)
                await asyncio.sleep(1)
        scanner = asyncio.create_task(scan())
        yield
        scanner.cancel()
        try: await scanner
        except asyncio.CancelledError: pass

    app = FastAPI(title='Checode', lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.store, app.state.keys = store, keys

    @app.exception_handler(Conflict)
    async def conflict_handler(request, exc):
        return JSONResponse({'detail': exc.message}, status_code=exc.status)

    @app.middleware('http')
    async def boundary(request, call_next):
        length = request.headers.get('content-length', '0')
        try: size = int(length)
        except ValueError: return JSONResponse({'detail': '无效 Content-Length'}, 400)
        limit = 2 * 1024 * 1024 * 1024 if request.url.path == '/api/tasks' else (128 * 1024 * 1024 if request.url.path.endswith('/finish') and request.url.path.startswith('/internal/tasks/') else 8 * 1024 * 1024)
        if size < 0 or size > limit:
            return JSONResponse({'detail': '请求内容超出大小限制'}, 413)
        # Require lengths on mutation bodies; no unlimited chunked JSON parsing.
        if request.method in ('POST', 'PUT') and 'content-length' not in request.headers:
            return JSONResponse({'detail': '需要 Content-Length'}, 411)
        response = await call_next(request)
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Cache-Control'] = 'no-store'
        return response

    def bearer(request):
        return request.headers.get('authorization', '').removeprefix('Bearer ')

    def owner(request: Request):
        return store.authorize(bearer(request))

    def admin(request: Request):
        if not secrets.compare_digest(bearer(request), keys['admin']):
            raise Conflict('管理员凭据无效。', 401)

    def internal(request: Request):
        if not secrets.compare_digest(bearer(request), keys['worker']):
            raise Conflict('节点凭据无效。', 401)

    @app.get('/api/health')
    def health():
        return {'service': 'Checode', 'version': '1.0.0'}

    @app.post('/api/session')
    def session():
        return {'token': store.session()}

    @app.get('/api/me')
    def me(user=Depends(owner)):
        return {'workspace': user[:12]}

    @app.post('/api/tasks')
    async def submit(request: Request, request_id: str, name: str, types: str = 'code,package',
                     rules: str = 'docs,readme,requirements,source,tests', user=Depends(owner)):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{8,100}', request_id): raise Conflict('request_id 格式无效', 422)
        selected = sorted(set(filter(None, types.split(','))))
        required = sorted(set(filter(None, rules.split(',')))) if 'package' in selected else []
        if not selected or not set(selected) <= {'code', 'package'} or not set(required) <= RULES:
            raise Conflict('检查类型或材料规则无效', 422)
        if not name.lower().endswith('.zip') or len(name) > 200 or any(c in name for c in '\\/:\x00'):
            raise Conflict('请上传文件名合法的 ZIP 文件', 422)
        path = store.root / 'inputs' / (uuid.uuid4().hex + '.zip')
        h, size = hashlib.sha256(), 0
        try:
            with path.open('wb') as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 2 * 1024 * 1024 * 1024: raise Conflict('ZIP 超过 2 GB', 413)
                    h.update(chunk)
                    f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            if not size: raise Conflict('文件为空', 422)
            task_id, reused = await asyncio.to_thread(store.submit, user, request_id, name, h.hexdigest(), path, selected, required)
            if reused: path.unlink(missing_ok=True)
            return {'task_id': task_id, 'reused': reused}
        except BaseException:
            # Only delete if no committed task references this candidate upload.
            with store.connect() as db:
                retained = db.execute('SELECT 1 FROM tasks WHERE input_path=?', (str(path),)).fetchone()
            if not retained: path.unlink(missing_ok=True)
            raise

    @app.get('/api/requests/{request_id}')
    def request_lookup(request_id: str, user=Depends(owner)):
        with store.connect() as db:
            row = db.execute('SELECT task_id FROM requests WHERE owner=? AND request_id=?', (user, request_id)).fetchone()
        if not row: raise Conflict('该请求尚未创建任务。', 404)
        return dict(row)

    @app.get('/api/tasks')
    def tasks(state: str = '', user=Depends(owner)):
        with store.connect() as db:
            rows = db.execute('SELECT * FROM tasks WHERE owner=? AND (? = \'\' OR state=?) ORDER BY created DESC LIMIT 200', (user, state, state)).fetchall()
        return [store.public(dict(r)) for r in rows]

    @app.get('/api/tasks/{task_id}')
    def task(task_id: str, user=Depends(owner)):
        return store.public(store.get(task_id, user), detail=True)

    @app.post('/api/tasks/{task_id}/cancel')
    def cancel(task_id: str, user=Depends(owner)):
        return {'state': store.cancel(task_id, user)}

    def report_data(task_id, user):
        task = store.get(task_id, user)
        if task['state'] != 'SUCCEEDED': raise Conflict('任务尚未成功完成。')
        raw = Path(task['result_path']).read_bytes()
        if hashlib.sha256(raw).hexdigest() != task['result_hash']:
            raise Conflict('结果完整性校验失败，请联系管理员。', 500)
        result = json.loads(raw)
        return {'task': store.public(task, detail=True), 'report': result}

    @app.get('/api/tasks/{task_id}/report')
    def report(task_id: str, user=Depends(owner)):
        return report_data(task_id, user)

    @app.get('/api/tasks/{task_id}/download/{format}')
    def download(task_id: str, format: str, user=Depends(owner)):
        data = report_data(task_id, user)
        if format == 'json':
            return JSONResponse(data, headers={'Content-Disposition': f'attachment; filename="Checode-{task_id}.json"'})
        if format == 'repair':
            repairs = (data['report'].get('code') or {}).get('repairs', [])
            if not repairs:
                raise Conflict('本次没有可自动修正的文件。', 404)
            task = store.get(task_id, user)
            try:
                output, size = build_repair_zip(task['input_path'], repairs, store.root/'tmp')
            except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
                raise Conflict('修正副本无法生成，请检查原始上传文件。', 409) from exc
            chunks = iter(lambda: output.read(1024 * 1024), b'')
            return StreamingResponse(chunks, media_type='application/zip', background=BackgroundTask(output.close),
                                     headers={'Content-Length': str(size), 'Content-Disposition': f'attachment; filename="Checode-{task_id}-fixed.zip"'})
        if format != 'html': raise Conflict('下载格式无效', 404)
        content = render_report(data)
        return HTMLResponse(content, headers={'Content-Disposition': f'attachment; filename="Checode-{task_id}.html"'})

    @app.get('/api/admin/{name}-demo', dependencies=[Depends(admin)])
    def demo_status(name: str):
        demo = demos.get(name)
        if demo is None: raise Conflict('演示不存在。', 404)
        return demo.snapshot()

    @app.post('/api/admin/{name}-demo', dependencies=[Depends(admin)], status_code=202)
    def start_demo(name: str):
        demo = demos.get(name)
        if demo is None: raise Conflict('演示不存在。', 404)
        try:
            return demo.start()
        except OSError as exc:
            raise Conflict('无法启动演示进程。', 503) from exc

    @app.get('/api/admin/overview', dependencies=[Depends(admin)])
    def overview():
        with store.connect() as db:
            workers = [dict(r) for r in db.execute('SELECT * FROM workers ORDER BY label,seen DESC')]
            tasks = [store.public(dict(r)) for r in db.execute('SELECT * FROM tasks ORDER BY created DESC LIMIT 200')]
        for worker in workers:
            worker['online'] = time.time() - worker['seen'] < store.lease
            worker['task'] = next((t['id'] for t in tasks if t['worker'] == worker['id'] and t['state'] == 'RUNNING'), None)
        return {'workers': workers, 'tasks': tasks, 'lease_seconds': store.lease}

    @app.post('/internal/claim', dependencies=[Depends(internal)])
    def claim(body: Claim):
        task = store.claim(body.worker, body.label)
        if not task: return {'task': None, 'lease_seconds': store.lease}
        return {'task': {k: task[k] for k in ('id', 'attempt', 'lease_token', 'input_hash', 'types', 'rules', 'expires', 'version')}, 'lease_seconds': store.lease}

    @app.post('/internal/tasks/{task_id}/heartbeat', dependencies=[Depends(internal)])
    def heartbeat(task_id: str, body: Lease):
        progress = body.progress
        if len(json.dumps(progress)) > 1500: raise Conflict('进度内容过长', 422)
        return {'expires': store.heartbeat(task_id, body.worker, body.attempt, body.token, progress)}

    @app.post('/internal/tasks/{task_id}/input', dependencies=[Depends(internal)])
    def input_file(task_id: str, body: Lease):
        task = store.get(task_id)
        if not store.valid(task, body.worker, body.attempt, body.token): raise Conflict('租约无效')
        return FileResponse(task['input_path'], media_type='application/zip')

    @app.post('/internal/tasks/{task_id}/finish', dependencies=[Depends(internal)])
    def finish(task_id: str, body: Finish):
        if not re.fullmatch('[0-9a-f]{32}', task_id): raise Conflict('任务编号无效', 422)
        if (body.result is None) == (body.error is None): raise Conflict('必须提交结果或错误之一', 422)
        return store.finish(task_id, body.worker, body.attempt, body.token, body.result, body.error, body.retryable)

    @app.get('/')
    def index(): return FileResponse(BASE / 'web' / 'index.html')

    app.mount('/static', StaticFiles(directory=BASE / 'web'), name='static')
    return app
