from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import time
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ConfigDict

ROOT = Path(__file__).resolve().parents[1]

def fail(code, message):
    raise HTTPException(code, message)

class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

class OpenSession(Input):
    content_id: str = Field(min_length=1, max_length=80)
    quality_mode: Literal['auto', 'low', 'high'] = 'auto'

class QualityConfig(Input):
    mode: Literal['auto', 'low', 'high']

class Feedback(Input):
    request_id: str
    bytes_received: int = Field(gt=0, le=4*1024*1024)
    elapsed_ms: float = Field(gt=0, le=120000)
    playback_seconds: float = Field(ge=0, le=10000)
    buffer_seconds: float = Field(ge=0, le=300)
    startup_ms: float = Field(default=0, ge=0, le=120000)
    stalls: int = Field(default=0, ge=0, le=10000)
    stall_ms: float = Field(default=0, ge=0, le=3600000)

class LinkConfig(Input):
    kbps: int = Field(ge=0, le=100000)

class NodeConfig(Input):
    enabled: bool = True
    delay_ms: int = Field(default=0, ge=0, le=10000)

class Strategy(Input):
    name: str

class Playback(Input):
    playback_seconds: float = Field(ge=0,le=10000)
    startup_ms: float = Field(ge=0,le=120000)
    stalls: int = Field(ge=0,le=10000)
    stall_ms: float = Field(ge=0,le=3600000)
    ended: bool = False

@dataclass
class Session:
    id: str
    content_id: str
    created: float = field(default_factory=time.monotonic)
    touched: float = field(default_factory=time.monotonic)
    next_seq: int = 0
    quality: str = 'low'
    quality_mode: str = 'auto'
    estimate: float = 0
    up_votes: int = 0
    limit_kbps: int = 0
    busy: bool = False
    pending: dict | None = None
    samples: int = 0
    playback_seconds: float = 0
    startup_ms: float = 0
    stalls: int = 0
    stall_ms: float = 0
    switches: int = 0
    ended: bool = False
    last_quality: str | None = None
    last_throughput: float = 0
    total_bytes: int = 0
    buffer_seconds: float = 0
    downloads: list = field(default_factory=list)
    acknowledged: deque = field(default_factory=lambda: deque(maxlen=64))

    def report(self):
        return {k: getattr(self, k) for k in ('id','content_id','next_seq','quality','quality_mode','estimate','limit_kbps','busy',
            'samples','playback_seconds','startup_ms','stalls','stall_ms','switches','ended',
            'last_quality','last_throughput','total_bytes','buffer_seconds')}

    def telemetry(self, body):
        self.playback_seconds=body.playback_seconds
        if body.startup_ms and not self.startup_ms:
            self.startup_ms=body.startup_ms
        # A delayed download feedback must not undo a newer playback report.
        self.stalls=max(self.stalls,body.stalls)
        self.stall_ms=max(self.stall_ms,body.stall_ms)

def update_abr(session, sample_bps, high_bandwidth):
    # Fast reduction, conservative upgrades. Each session owns all estimator state.
    session.estimate = sample_bps if not session.estimate else 0.65*sample_bps + 0.35*session.estimate
    previous = session.quality
    if session.quality_mode != 'auto':
        session.quality, session.up_votes = session.quality_mode, 0
    elif min(sample_bps, session.estimate) * 0.75 < high_bandwidth:
        session.quality, session.up_votes = 'low', 0
    else:
        session.up_votes += 1
        if session.up_votes >= 2:
            session.quality = 'high'
    session.switches += previous != session.quality
    return session.quality

class Cache:
    def __init__(self, capacity):
        self.capacity, self.size = capacity, 0
        self.data = OrderedDict()
        self.hits = self.misses = self.evictions = self.coalesced = 0

    def get(self, key):
        if key not in self.data:
            self.misses += 1
            return None
        self.hits += 1
        self.data.move_to_end(key)
        return self.data[key]

    def put(self, key, value):
        if key in self.data:
            self.size -= len(self.data.pop(key)[0])
        if len(value[0]) > self.capacity:
            return
        while self.data and self.size + len(value[0]) > self.capacity:
            _, old = self.data.popitem(last=False)
            self.size -= len(old[0]); self.evictions += 1
        self.data[key] = value
        self.size += len(value[0])

    def clear(self):
        self.data.clear(); self.size = 0
        self.hits = self.misses = self.coalesced = self.evictions = 0

    def report(self):
        return {k: getattr(self,k) for k in ('capacity','size','hits','misses','evictions','coalesced')} | {'entries':len(self.data)}

class State:
    def __init__(self):
        self.role = os.getenv('CINEMA_ROLE','proxy')
        self.catalog = {x['id']:x for x in json.loads((ROOT/'media'/'catalog.json').read_text(encoding='utf-8'))}
        self.sessions = {}
        self.history = deque(maxlen=200)
        self.events = deque(maxlen=160)
        self.cache = Cache(int(os.getenv('CACHE_BYTES', str(16*1024*1024))))
        self.inflight = {}
        self.slots = asyncio.Semaphore(16)
        self.nodes = [{'id': 'node-a', 'url': os.getenv('NODE_A_URL','http://127.0.0.1:9201'), 'healthy':False,'active':0,'requests':0,'failures':0},
                      {'id': 'node-b', 'url': os.getenv('NODE_B_URL','http://127.0.0.1:9202'), 'healthy':False,'active':0,'requests':0,'failures':0}]
        self.enabled = True
        self.delay_ms = 0
        self.strategy = 'least_inflight'
        self.turn = 0
        self.client = None
        self.measurements=deque(maxlen=5000)
        self.admin_token = os.getenv('CINEMA_ADMIN_TOKEN',secrets.token_urlsafe(24))
        self.logdir = Path(os.getenv('CINEMA_LOG_DIR',str(ROOT/'logs'/'live')))
        self.logdir.mkdir(parents=True,exist_ok=True)
        self.log = (self.logdir/f'{self.role}.jsonl').open('a',encoding='utf-8',buffering=1)

    def event(self, event, **fields):
        row = {'time':datetime.now(timezone.utc).isoformat(),'role':self.role,'event':event,**fields}
        self.events.append(row)
        self.log.write(json.dumps(row,ensure_ascii=False)+'\n')

    def content(self, cid):
        if cid not in self.catalog:
            fail(404,'CONTENT_NOT_FOUND: 内容编号不存在')
        return self.catalog[cid]

    def file_info(self,cid,quality,name):
        c = self.content(cid)
        variant = next((v for v in c['variants'] if v['id']==quality),None)
        if not variant or name not in variant['files']:
            fail(404,'SEGMENT_NOT_FOUND: 码率或分片不存在')
        return variant['files'][name]

    def session(self,sid):
        if sid not in self.sessions:
            fail(404,'SESSION_NOT_FOUND: 会话不存在或已过期')
        s = self.sessions[sid]
        s.touched = time.monotonic()
        return s

    async def health(self):
        async def check(n):
            was = n['healthy']
            try:
                r = await self.client.get(n['url']+'/health',timeout=0.8)
                n['healthy'] = r.status_code == 200 and r.json().get('role')==n['id']
            except (httpx.HTTPError,ValueError):
                n['healthy'] = False
            if was != n['healthy']:
                self.event('node_health',node=n['id'],healthy=n['healthy'])
        await asyncio.gather(*(check(n) for n in self.nodes))

    async def maintenance(self):
        while True:
            await self.health()
            now = time.monotonic()
            for sid,s in list(self.sessions.items()):
                if not s.busy and now-s.touched>120:
                    self.history.append(s.report())
                    del self.sessions[sid]
                    self.event('session_expired',session=sid)
            await asyncio.sleep(1)

    async def origin_fetch(self,key):
        cid, quality, name = key
        info = self.file_info(*key)
        async with self.slots:
            candidates = [n for n in self.nodes if n['healthy']]
            if not candidates:
                await self.health()
                candidates = [n for n in self.nodes if n['healthy']]
            self.turn += 1
            candidates.sort(key=lambda n: (n['active'] if self.strategy=='least_inflight' else 0,
                                           (self.nodes.index(n)-self.turn)%len(self.nodes)))
            for n in candidates:
                n['active']+=1; n['requests']+=1
                begin = time.perf_counter()
                try:
                    async with asyncio.timeout(3):
                        async with self.client.stream('GET',f"{n['url']}/media/{cid}/{quality}/{name}") as r:
                            r.raise_for_status()
                            data = bytearray()
                            async for chunk in r.aiter_bytes():
                                data.extend(chunk)
                                if len(data)>min(info['size'],4*1024*1024):
                                    raise ValueError('oversized segment')
                    data = bytes(data)
                    if len(data)!=info['size'] or hashlib.sha256(data).hexdigest()!=info['sha256']:
                        raise ValueError('segment integrity mismatch')
                    result = (data,n['id'])
                    self.cache.put(key,result)
                    self.event('origin_fetch',node=n['id'],content=cid,quality=quality,file=name,bytes=len(data),
                               status=200,elapsed_ms=round((time.perf_counter()-begin)*1000,2))
                    return result
                except (httpx.HTTPError,TimeoutError,ValueError) as exc:
                    n['failures']+=1; n['healthy']=False
                    self.event('failover',node=n['id'],content=cid,quality=quality,file=name,
                               error=str(exc) or type(exc).__name__,error_type=type(exc).__name__,
                               elapsed_ms=round((time.perf_counter()-begin)*1000,2))
                finally:
                    n['active']-=1
        fail(503,'ALL_NODES_UNAVAILABLE: 无健康内容节点或分片获取失败')

    async def fetch(self,key):
        cached = self.cache.get(key)
        if cached is not None:
            return *cached,'HIT'
        if key in self.inflight:
            self.cache.coalesced+=1
            data,node = await asyncio.shield(self.inflight[key])
            return data,node,'COALESCED'
        if len(self.inflight)>=32:
            fail(503,'ORIGIN_BUSY: 源站请求队列已满，请稍后重试')
        task = asyncio.create_task(self.origin_fetch(key))
        self.inflight[key]=task
        def done(t):
            self.inflight.pop(key,None)
            if not t.cancelled():
                t.exception()  # Retrieve failures even if all waiting clients disconnected.
        task.add_done_callback(done)
        data,node = await asyncio.shield(task)
        return data,node,'MISS'

@asynccontextmanager
async def lifespan(app):
    state = State()
    app.state.s = state
    state.client = httpx.AsyncClient(timeout=2,trust_env=False,limits=httpx.Limits(max_connections=24))
    maint = None
    if state.role=='proxy':
        await state.health()
        maint = asyncio.create_task(state.maintenance())
    state.event('service_started')
    yield
    if maint:
        maint.cancel()
        with suppress(asyncio.CancelledError): await maint
    tasks=list(state.inflight.values())
    for task in tasks: task.cancel()
    await asyncio.gather(*tasks,return_exceptions=True)
    await state.client.aclose()
    state.log.close()

app = FastAPI(title='帧间 FRAME / Project1',lifespan=lifespan)

class GuardMiddleware:
    """Pure ASGI: preserve transport backpressure and disconnect propagation."""
    def __init__(self, app):
        self.app=app

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':
            return await self.app(scope,receive,send)
        request=Request(scope)
        origin=request.headers.get('origin')
        if origin and origin.rstrip('/')!=str(request.base_url).rstrip('/'):
            return await JSONResponse({'detail':'CROSS_ORIGIN_DENIED'},status_code=403)(scope,receive,send)
        st=scope['app'].state.s
        if st.role!='proxy' and (scope['path'].startswith(('/api/','/static/')) or scope['path']=='/'):
            return await JSONResponse({'detail':'PROXY_ENDPOINT_ONLY'},status_code=404)(scope,receive,send)
        async def response_send(message):
            if message['type']=='http.response.start':
                message={**message,'headers':[(k,v) for k,v in message.get('headers',[])
                    if k.lower() not in (b'cache-control',b'x-content-type-options')]+
                    [(b'x-content-type-options',b'nosniff'),(b'cache-control',b'no-store')]}
            await send(message)
        await self.app(scope,receive,response_send)

app.add_middleware(GuardMiddleware)

@app.exception_handler(RequestValidationError)
async def invalid_input(request,exc):
    request.app.state.s.event('http_error',path=request.url.path,status=422,error='INVALID_INPUT')
    # Keep values out of diagnostics: NaN itself cannot be serialized as strict JSON.
    errors=[{'type':e['type'],'loc':list(e['loc']),'msg':e['msg']} for e in exc.errors()]
    return JSONResponse({'detail':errors},status_code=422)

@app.exception_handler(HTTPException)
async def error(request,exc):
    request.app.state.s.event('http_error',path=request.url.path,status=exc.status_code,error=str(exc.detail))
    return JSONResponse({'detail':exc.detail},status_code=exc.status_code)

def local_admin(request):
    if request.client.host not in ('127.0.0.1','::1','testclient'):
        fail(403,'LOCAL_ONLY: 实验控制仅限本机')
    if request.headers.get('x-admin-token')!=request.app.state.s.admin_token:
        fail(403,'ADMIN_TOKEN_REQUIRED')

@app.get('/health')
async def health(request:Request):
    s=request.app.state.s
    return JSONResponse({'app':'frame-project1','pid':os.getpid(),'instance':os.getenv('CINEMA_INSTANCE','standalone'),
                         'role':s.role,'enabled':s.enabled},status_code=200 if s.enabled else 503)

@app.get('/media/{cid}/{quality}/{name}')
async def origin_file(cid:str,quality:str,name:str,request:Request):
    st=request.app.state.s
    if st.role not in ('node-a','node-b'): fail(404,'NODE_ENDPOINT_ONLY')
    if not st.enabled: fail(503,'NODE_DISABLED')
    st.file_info(cid,quality,name)
    if st.delay_ms: await asyncio.sleep(st.delay_ms/1000)
    path=ROOT/'media'/st.role/cid/quality/name
    if not path.is_file(): fail(404,'SEGMENT_FILE_MISSING')
    st.event('node_request',content=cid,quality=quality,file=name,bytes=path.stat().st_size,status=200)
    return FileResponse(path,media_type='video/mp4')

@app.post('/internal/config')
async def origin_config(config:NodeConfig,request:Request):
    local_admin(request)
    st=request.app.state.s
    if st.role=='proxy': fail(404,'NODE_ENDPOINT_ONLY')
    st.enabled,st.delay_ms=config.enabled,config.delay_ms
    st.event('node_config',**config.model_dump())
    return config

@app.get('/api/catalog')
async def catalog(request:Request):
    return list(request.app.state.s.catalog.values())

@app.get('/api/content/{cid}')
async def manifest(cid:str,request:Request):
    return request.app.state.s.content(cid)

@app.get('/api/sources')
async def sources():
    return [
        {'platform':'Blender Studio','title':'开放电影作品目录','url':'https://studio.blender.org/films/','mode':'official_link'},
        {'platform':'Blender Video / PeerTube','title':'Blender 官方视频平台','url':'https://video.blender.org/','mode':'official_link'},
        {'platform':'Peach Project','title':'Big Buck Bunny 原作','url':'https://peach.blender.org/','mode':'official_link'}]

@app.post('/api/sessions',status_code=201)
async def open_session(body:OpenSession,request:Request):
    st=request.app.state.s
    st.content(body.content_id)
    if len(st.sessions)>=64: fail(503,'SESSION_LIMIT')
    s=Session(secrets.token_urlsafe(18),body.content_id)
    s.quality_mode=body.quality_mode
    s.quality='high' if body.quality_mode=='high' else 'low'
    st.sessions[s.id]=s
    st.event('session_open',session=s.id,content=s.content_id,quality_mode=s.quality_mode)
    return {'session_id':s.id,'manifest':st.catalog[s.content_id]}

@app.get('/api/sessions/{sid}')
async def get_session(sid:str,request:Request):
    return request.app.state.s.session(sid).report()

@app.delete('/api/sessions/{sid}')
async def close_session(sid:str,request:Request):
    st=request.app.state.s
    s=st.session(sid)
    st.history.append(s.report())
    del st.sessions[sid]
    st.event('session_close',session=sid,**{k:v for k,v in s.report().items() if k!='id'})
    return {'closed':True}

@app.get('/api/sessions/{sid}/init/{quality}')
async def init_segment(sid:str,quality:str,request:Request):
    st=request.app.state.s; s=st.session(sid)
    st.file_info(s.content_id,quality,'init.mp4')
    data,node,cache=await st.fetch((s.content_id,quality,'init.mp4'))
    from fastapi.responses import Response
    st.event('init',session=sid,node=node,quality=quality,cache=cache,bytes=len(data))
    return Response(data,media_type='video/mp4',headers={'X-Node':node,'X-Cache':cache})

class BoundedStream(StreamingResponse):
    def __init__(self,*args,on_finish=None,**kwargs):
        super().__init__(*args,**kwargs)
        self.on_finish=on_finish
        self.bytes_written=0
        self.completed=False

    async def __call__(self,scope,receive,send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            close=getattr(self.body_iterator,'aclose',None)
            if close: await close()
            if self.on_finish: self.on_finish(self.completed,self.bytes_written)

    async def stream_response(self, send):
        async def timed_send(message):
            await asyncio.wait_for(send(message),timeout=10)
            if message['type']=='http.response.body':
                self.bytes_written+=len(message.get('body',b''))
        try:
            await super().stream_response(timed_send)
            self.completed=True
        finally:
            close=getattr(self.body_iterator,'aclose',None)
            if close: await close()

@app.get('/api/sessions/{sid}/segments/{seq}')
async def segment(sid:str,seq:int,request:Request):
    st=request.app.state.s; s=st.session(sid)
    content=st.content(s.content_id)
    if seq<0 or seq>=content['segments']: fail(404,'SEGMENT_OUT_OF_RANGE')
    if s.busy or s.pending: fail(409,'FEEDBACK_REQUIRED: 请完成当前分片反馈或取消请求')
    if seq!=s.next_seq: fail(409,'OUT_OF_ORDER: 分片序号与会话进度不一致')
    s.busy=True
    quality=s.quality
    rid=secrets.token_hex(12)
    begin=time.perf_counter()
    try:
        data,node,cache=await st.fetch((s.content_id,quality,f'seg{seq:03d}.m4s'))
    except BaseException:
        s.busy=False
        raise
    s.pending={'id':rid,'seq':seq,'bytes':len(data),'quality':quality,'node':node,'cache':cache,
               'start':begin,'complete':False}
    async def body():
        for pos in range(0,len(data),8192):
            if sid not in st.sessions or await request.is_disconnected(): return
            chunk=data[pos:pos+8192]
            if s.limit_kbps:
                await asyncio.sleep(len(chunk)*8/(s.limit_kbps*1000))
            yield chunk
    def finish(complete,bytes_written):
        complete=complete and bytes_written==len(data)
        s.busy=False; s.touched=time.monotonic()
        if complete and s.pending and s.pending['id']==rid:
            s.pending['complete']=True
        elif not complete:
            s.pending=None
        st.event('delivery' if complete else 'client_disconnected',session=sid,request_id=rid,content=s.content_id,
                 seq=seq,quality=quality,node=node,cache=cache,bytes=bytes_written,expected_bytes=len(data),
                 status=200 if complete else 499,elapsed_ms=round((time.perf_counter()-begin)*1000,2))
    return BoundedStream(body(),on_finish=finish,media_type='video/mp4',headers={
        'Content-Length':str(len(data)),'X-Request-ID':rid,'X-Quality':quality,'X-Node':node,'X-Cache':cache,
        'X-SHA256':hashlib.sha256(data).hexdigest()})

@app.post('/api/sessions/{sid}/feedback')
async def feedback(sid:str,body:Feedback,request:Request):
    st=request.app.state.s; s=st.session(sid)
    if body.request_id in s.acknowledged: return {'duplicate':True,**s.report()}
    p=s.pending
    if not p or p['id']!=body.request_id: fail(409,'UNKNOWN_REQUEST')
    if s.busy or not p['complete']: fail(409,'TRANSFER_NOT_COMPLETE')
    if body.bytes_received!=p['bytes']: fail(422,'BYTE_COUNT_MISMATCH')
    # A client timing is telemetry, not a trusted security measurement. Reject obvious fabrication.
    wall_ms=(time.perf_counter()-p['start'])*1000
    if body.elapsed_ms>wall_ms+1000: fail(422,'INVALID_DURATION')
    if body.playback_seconds>st.catalog[s.content_id]['duration']+1: fail(422,'INVALID_PLAYBACK_POSITION')
    bps=body.bytes_received*8000/body.elapsed_ms
    high=st.catalog[s.content_id]['variants'][1]['bandwidth']
    previous=s.quality
    update_abr(s,bps,high)
    s.samples+=1; s.next_seq=p['seq']+1
    s.telemetry(body)
    s.last_quality=p['quality']; s.last_throughput=bps
    s.total_bytes+=body.bytes_received; s.buffer_seconds=body.buffer_seconds
    s.downloads.append({'seq':p['seq'],'quality':p['quality'],'ms':body.elapsed_ms,'bps':bps})
    s.acknowledged.append(body.request_id); s.pending=None
    st.measurements.append({'elapsed_ms':body.elapsed_ms,'bytes':body.bytes_received,'throughput_bps':bps})
    st.event('feedback',session=sid,request_id=body.request_id,content=s.content_id,seq=p['seq'],quality=p['quality'],
             next_quality=s.quality,node=p['node'],cache=p['cache'],throughput_bps=round(bps),estimate_bps=round(s.estimate),
             elapsed_ms=body.elapsed_ms,bytes=body.bytes_received,buffer_seconds=body.buffer_seconds,
             startup_ms=body.startup_ms,stalls=body.stalls,stall_ms=body.stall_ms,switched=previous!=s.quality)
    return s.report()

@app.post('/api/sessions/{sid}/cancel')
async def cancel_segment(sid:str,request:Request):
    s=request.app.state.s.session(sid)
    if s.busy: fail(409,'TRANSFER_STILL_ACTIVE')
    s.pending=None
    return {'cancelled':True,'next_seq':s.next_seq}

@app.post('/api/sessions/{sid}/playback')
async def playback(sid:str,body:Playback,request:Request):
    st=request.app.state.s; s=st.session(sid)
    if body.playback_seconds>st.catalog[s.content_id]['duration']+1: fail(422,'INVALID_PLAYBACK_POSITION')
    s.telemetry(body)
    s.ended=body.ended
    st.event('playback_ended' if body.ended else 'playback',session=sid,**body.model_dump())
    return s.report()

@app.get('/api/metrics')
async def metrics(request:Request):
    st=request.app.state.s
    values=sorted(r['elapsed_ms'] for r in st.measurements)
    def percentile(p):
        if not values: return None
        import math
        return round(values[max(0,math.ceil(len(values)*p)-1)],2)
    transfers={'samples':len(values),'p50_ms':percentile(.5),'p95_ms':percentile(.95),
               'bytes':sum(r['bytes'] for r in st.measurements)}
    return {'nodes':st.nodes,'cache':st.cache.report(),'sessions':[s.report() for s in st.sessions.values()],
            'recent_sessions':list(st.history),'events':list(st.events),'strategy':st.strategy,
            'origin_inflight':len(st.inflight),'transfers':transfers}

@app.get('/api/control-token')
async def control_token(request:Request):
    if request.client.host not in ('127.0.0.1','::1','testclient'): fail(403,'LOCAL_ONLY')
    # Reject foreign Host headers (DNS rebinding); controls are intentionally local demo tools.
    if request.url.hostname not in ('localhost','127.0.0.1','::1','testserver'): fail(403,'LOCAL_HOST_REQUIRED')
    return {'token':request.app.state.s.admin_token}

@app.post('/api/control/nodes/{nid}')
async def configure_node(nid:str,body:NodeConfig,request:Request):
    local_admin(request); st=request.app.state.s
    n=next((n for n in st.nodes if n['id']==nid),None)
    if not n: fail(404,'NODE_NOT_FOUND')
    try:
        r=await st.client.post(n['url']+'/internal/config',json=body.model_dump(),headers={'X-Admin-Token':st.admin_token})
        r.raise_for_status()
    except httpx.HTTPError: fail(503,'NODE_CONTROL_UNREACHABLE: 节点进程不可达，请通过启动器恢复')
    await st.health()
    return {'node':nid,**body.model_dump()}

@app.post('/api/control/sessions/{sid}/limit')
async def configure_link(sid:str,body:LinkConfig,request:Request):
    local_admin(request)
    s=request.app.state.s.session(sid); s.limit_kbps=body.kbps
    request.app.state.s.event('client_limit',session=sid,kbps=body.kbps)
    return s.report()

@app.post('/api/control/sessions/{sid}/quality')
async def configure_quality(sid:str,body:QualityConfig,request:Request):
    local_admin(request)
    st=request.app.state.s; s=st.session(sid)
    if s.quality_mode != body.mode:
        previous=s.quality
        s.quality_mode=body.mode
        s.up_votes=0
        # Resume automatic mode conservatively; fresh feedback decides upgrades.
        s.quality='high' if body.mode=='high' else 'low'
        s.switches+=previous!=s.quality
        st.event('quality_mode',session=sid,mode=body.mode,next_quality=s.quality,next_seq=s.next_seq)
    return s.report()

@app.post('/api/control/cache/clear')
async def clear_cache(request:Request):
    local_admin(request)
    st=request.app.state.s
    if st.inflight: fail(409,'CACHE_BUSY')
    st.cache.clear(); st.event('cache_cleared')
    return st.cache.report()

@app.post('/api/control/strategy')
async def strategy(body:Strategy,request:Request):
    local_admin(request)
    if body.name not in ('round_robin','least_inflight'): fail(422,'INVALID_STRATEGY')
    request.app.state.s.strategy=body.name
    return body

@app.get('/')
async def index():
    return FileResponse(ROOT/'web'/'index.html')

app.mount('/static',StaticFiles(directory=ROOT/'web'),name='static')
