from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Request
from fastapi.responses import FileResponse,JSONResponse,RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from backend.config import ROOT
from backend.database import Session
from backend.models import CollectionRun,ImportRun,BenchmarkRun,now
from backend.routers import admin,jobs,stats,options,trace,auth,favorites


@asynccontextmanager
async def lifespan(app):
    # 本地单进程服务；进程重启后不把旧的未完成任务显示为仍在运行。
    with Session.begin() as db:
        for model in (CollectionRun,ImportRun,BenchmarkRun):
            values={'status':'failed','error':'服务重启中断任务；已提交数据和证据保留'}
            if hasattr(model,'ended_at'):
                values['ended_at']=now()
            db.execute(update(model).where(model.status.in_(['running','pending'])).values(**values))
    yield


app=FastAPI(title='JobLens 招聘岗位数据治理',lifespan=lifespan)
app.include_router(auth.router)
app.include_router(favorites.router)
app.include_router(admin.router)
app.include_router(jobs.router)
app.include_router(stats.router)
app.include_router(options.router)
app.include_router(trace.router)
app.mount('/static',StaticFiles(directory=ROOT/'frontend'),name='static')


@app.exception_handler(SQLAlchemyError)
async def database_error(request,exc):
    return JSONResponse(status_code=503,content={'detail':'数据库操作失败，请检查连接、初始化状态及服务日志'})


@app.get('/admin',include_in_schema=False)
def admin_page(user=Depends(auth.current_user)):
    if user is None:
        return RedirectResponse('/login', status_code=303)
    if not user.is_admin:
        return RedirectResponse('/', status_code=303)
    return FileResponse(ROOT/'frontend/admin.html')


@app.get('/',include_in_schema=False)
def analysis_page():
    return FileResponse(ROOT/'frontend/index.html')


@app.get('/login', include_in_schema=False)
@app.get('/register', include_in_schema=False)
def account_page():
    return FileResponse(ROOT/'frontend/auth.html')

@app.middleware('http')
async def account_boundary(request: Request, call_next):
    if request.url.path == '/static/admin.html':
        return RedirectResponse('/admin', status_code=303)
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and request.url.path.startswith('/api/'):
        origin = request.headers.get('origin')
        if (origin and origin != str(request.base_url).rstrip('/')) or request.headers.get('sec-fetch-site') == 'cross-site':
            return JSONResponse(status_code=403, content={'detail': '请求来源不匹配'})
    response = await call_next(request)
    if request.url.path.startswith('/api/') or request.url.path in ('/admin','/','/favorites'):
        response.headers['Cache-Control'] = 'no-store'
    if request.url.path in ('/','/admin','/favorites'):
        response.headers['Clear-Site-Data'] = '"cache"'
    return response


@app.get('/favorites', include_in_schema=False)
def favorites_page(user=Depends(auth.current_user)):
    if user is None:
        return RedirectResponse('/login',status_code=303)
    return FileResponse(ROOT/'frontend/favorites.html')
