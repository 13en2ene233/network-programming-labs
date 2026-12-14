import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time

import httpx
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from run import start_services,stop_services
from cinema.server import Cache,Session,update_abr,BoundedStream

@pytest.fixture(scope='module')
def service():
    children,token=start_services(18101,19201,19202,ROOT/'logs'/'tests')
    with httpx.Client(base_url='http://127.0.0.1:18101',trust_env=False,timeout=20) as client:
        yield client,{'X-Admin-Token':token},children
    stop_services(children)

def session(client,cid='bbb-meadow'):
    r=client.post('/api/sessions',json={'content_id':cid});assert r.status_code==201
    return r.json()['session_id']

def download(client,sid,seq):
    begin=time.perf_counter()
    r=client.get(f'/api/sessions/{sid}/segments/{seq}')
    elapsed=(time.perf_counter()-begin)*1000
    assert r.status_code==200,r.text
    assert hashlib.sha256(r.content).hexdigest()==r.headers['x-sha256']
    body={'request_id':r.headers['x-request-id'],'bytes_received':len(r.content),'elapsed_ms':elapsed,
          'playback_seconds':seq*4,'buffer_seconds':4}
    f=client.post(f'/api/sessions/{sid}/feedback',json=body)
    assert f.status_code==200,f.text
    return r,f,body

def test_cache_lru_and_size():
    c=Cache(6);c.put('a',(b'aaa','a'));c.put('b',(b'bbb','b'))
    assert c.get('a')[0]==b'aaa'
    c.put('c',(b'ccc','c'))
    assert c.get('b') is None and c.size==6 and c.evictions==1
    c.put('huge',(b'1234567','a'));assert 'huge' not in c.data
    c.clear();assert c.size==0 and not c.data

def test_abr_independent_hysteresis():
    a,b=Session('a','c'),Session('b','c')
    assert update_abr(a,5e6,1064000)=='low'
    assert update_abr(a,5e6,1064000)=='high'
    assert b.quality=='low' and b.estimate==0
    assert update_abr(a,300000,1064000)=='low'
    assert a.switches==2

def test_manual_quality_overrides_abr():
    s=Session('manual','c',quality_mode='high')
    assert update_abr(s,100000,1064000)=='high'
    assert s.estimate==100000
    s.quality_mode='low'
    for _ in range(3): assert update_abr(s,10e6,1064000)=='low'
    s.quality_mode='auto'
    assert update_abr(s,10e6,1064000)=='low'
    assert update_abr(s,10e6,1064000)=='high'

def test_manual_quality_http_and_session_isolation(service):
    c,h,_=service
    opened=c.post('/api/sessions',json={'content_id':'bbb-meadow','quality_mode':'high'})
    assert opened.status_code==201
    a=opened.json()['session_id']; b=session(c)
    path=f'/api/control/sessions/{a}/quality'
    try:
        assert c.post(path,json={'mode':'low'}).status_code==403
        assert c.post(path,json={'mode':'invalid'},headers=h).status_code==422
        # Change mode while a completed high fragment still awaits feedback.
        started=time.perf_counter()
        r=c.get(f'/api/sessions/{a}/segments/0')
        assert r.headers['x-quality']=='high'
        assert c.post(path,json={'mode':'low'},headers=h).status_code==200
        feedback={'request_id':r.headers['x-request-id'],'bytes_received':len(r.content),
                  'elapsed_ms':(time.perf_counter()-started)*1000,'playback_seconds':0,'buffer_seconds':4}
        assert c.post(f'/api/sessions/{a}/feedback',json=feedback).json()['quality']=='low'
        for seq in (1,2,3):
            r,f,_=download(c,a,seq)
            assert r.headers['x-quality']=='low' and f.json()['quality_mode']=='low'
        other=c.get(f'/api/sessions/{b}').json()
        assert other['quality_mode']=='auto' and other['next_seq']==0
        c.post(path,json={'mode':'high'},headers=h)
        assert download(c,a,4)[0].headers['x-quality']=='high'
        c.post(path,json={'mode':'auto'},headers=h)
        assert c.get(f'/api/sessions/{a}').json()['quality']=='low'
        download(c,a,5); download(c,a,6)
        assert c.get(f'/api/sessions/{a}').json()['quality']=='high'
    finally:
        c.delete(f'/api/sessions/{a}');c.delete(f'/api/sessions/{b}')

@pytest.mark.parametrize('path,status',[
    ('/api/content/does-not-exist',404),('/api/sessions/unknown',404),
    ('/api/sessions/unknown/segments/0',404),('/media/bbb-meadow/low/init.mp4',404)])
def test_missing_and_wrong_role(service,path,status):
    assert service[0].get(path).status_code==status

def test_manifest_and_two_nodes(service):
    c,_,_=service
    manifest=c.get('/api/content/bbb-meadow').json()
    assert len(manifest['variants'])==2 and manifest['segments']==16
    assert all(v['durations']==manifest['variants'][0]['durations'] for v in manifest['variants'])
    m=c.get('/api/metrics').json();assert all(n['healthy'] for n in m['nodes'])
    sid=session(c)
    for quality in ('low','high'):
        init=c.get(f'/api/sessions/{sid}/init/{quality}')
        assert init.status_code==200 and b'ftyp' in init.content[:16]
    c.delete(f'/api/sessions/{sid}')

def test_real_http_cache_and_integrity(service):
    c,h,_=service;c.post('/api/control/cache/clear',headers=h)
    a=session(c);b=session(c)
    first,_,_=download(c,a,0);second,_,_=download(c,b,0)
    assert first.headers['x-cache']=='MISS' and second.headers['x-cache']=='HIT'
    assert first.content==second.content
    c.delete(f'/api/sessions/{a}');c.delete(f'/api/sessions/{b}')

def test_feedback_idempotency_and_validation(service):
    c,_,_=service;s=session(c)
    _,reply,body=download(c,s,0)
    duplicate=c.post(f'/api/sessions/{s}/feedback',json=body)
    assert duplicate.json()['duplicate'] and duplicate.json()['samples']==1
    body['request_id']='unknown'
    assert c.post(f'/api/sessions/{s}/feedback',json=body).status_code==409
    body['elapsed_ms']=-1
    assert c.post(f'/api/sessions/{s}/feedback',json=body).status_code==422
    assert c.get(f'/api/sessions/{s}/segments/4').status_code==409
    assert c.get(f'/api/sessions/{s}/segments/-1').status_code==404
    assert c.get(f'/api/sessions/{s}/init/ultra').status_code==404
    c.delete(f'/api/sessions/{s}')

def test_pending_and_byte_count(service):
    c,_,_=service;s=session(c);r=c.get(f'/api/sessions/{s}/segments/0')
    assert c.get(f'/api/sessions/{s}/segments/0').status_code==409
    body={'request_id':r.headers['x-request-id'],'bytes_received':1,'elapsed_ms':10,'playback_seconds':0,'buffer_seconds':0}
    assert c.post(f'/api/sessions/{s}/feedback',json=body).status_code==422
    assert c.post(f'/api/sessions/{s}/cancel').status_code==200
    download(c,s,0);c.delete(f'/api/sessions/{s}')

def test_control_protection(service):
    c,h,_=service
    assert c.post('/api/control/cache/clear').status_code==403
    assert c.post('/api/control/nodes/unknown',headers=h,json={'enabled':False}).status_code==404
    assert c.post('/api/control/strategy',headers=h,json={'name':'invalid'}).status_code==422
    assert c.get('/api/control-token',headers={'Origin':'https://foreign.invalid'}).status_code==403
    assert c.get('/api/control-token',headers={'Host':'foreign.invalid'}).status_code==403

def test_playback_final_metrics_and_official_sources(service):
    c,_,_=service;s=session(c)
    sources=c.get('/api/sources').json()
    assert len({v['platform'] for v in sources})>=2 and all(v['mode']=='official_link' for v in sources)
    body={'playback_seconds':64,'startup_ms':120,'stalls':2,'stall_ms':500,'ended':True}
    r=c.post(f'/api/sessions/{s}/playback',json=body)
    assert r.status_code==200 and r.json()['stalls']==2 and r.json()['playback_seconds']==64
    body['playback_seconds']=1000
    assert c.post(f'/api/sessions/{s}/playback',json=body).status_code==422
    c.delete(f'/api/sessions/{s}')

def test_late_feedback_cannot_erase_playback_stalls(service):
    c,_,_=service;s=session(c)
    c.post(f'/api/sessions/{s}/playback',json={'playback_seconds':1,'startup_ms':100,'stalls':2,'stall_ms':700})
    _,reply,_=download(c,s,0)
    assert reply.json()['stalls']==2 and reply.json()['stall_ms']==700
    assert reply.json()['startup_ms']==100 and reply.json()['total_bytes']>0
    assert reply.json()['last_quality']=='low' and reply.json()['last_throughput']>0
    c.delete(f'/api/sessions/{s}')

def test_nonfinite_feedback_is_a_clear_422(service):
    c,_,_=service;s=session(c)
    raw='{"request_id":"x","bytes_received":1,"elapsed_ms":NaN,"playback_seconds":0,"buffer_seconds":0}'
    assert c.post(f'/api/sessions/{s}/feedback',content=raw,headers={'Content-Type':'application/json'}).status_code==422
    c.delete(f'/api/sessions/{s}')

def test_origin_does_not_expose_proxy_api(service):
    with httpx.Client(base_url='http://127.0.0.1:19201',trust_env=False) as c:
        assert c.get('/api/control-token').status_code==404
        assert c.post('/api/sessions',json={'content_id':'bbb-meadow'}).status_code==404
        assert c.get('/health').json()['role']=='node-a'

def test_partial_send_cleanup_including_failed_headers():
    async def run():
        finish=[]
        async def chunks(): yield b'bytes'
        async def receive(): await asyncio.sleep(30)
        async def send(message): raise OSError('socket closed before headers')
        stream=BoundedStream(chunks(),on_finish=lambda done,n:finish.append((done,n)))
        with pytest.raises(Exception):
            await stream({'type':'http','asgi':{'spec_version':'2.4'}},receive,send)
        assert finish==[(False,0)]
    asyncio.run(run())

def test_abr_real_client_speed(service):
    c,h,_=service;s=session(c)
    download(c,s,0);_,reply,_=download(c,s,1)
    assert reply.json()['quality']=='high'
    c.post(f'/api/control/sessions/{s}/limit',headers=h,json={'kbps':500})
    r,reply,_=download(c,s,2)
    assert r.headers['x-quality']=='high' and reply.json()['quality']=='low'
    assert reply.json()['estimate']>0
    c.delete(f'/api/sessions/{s}')

def test_failover_and_all_unavailable(service):
    c,h,_=service
    try:
        c.post('/api/control/cache/clear',headers=h)
        c.post('/api/control/nodes/node-a',headers=h,json={'enabled':False})
        s=session(c,'bbb-trouble');r,_,_=download(c,s,0)
        assert r.headers['x-node']=='node-b'
        c.post('/api/control/nodes/node-b',headers=h,json={'enabled':False})
        assert c.get(f'/api/sessions/{s}/segments/1').status_code==503
        c.post('/api/control/nodes/node-b',headers=h,json={'enabled':True})
        download(c,s,1);c.delete(f'/api/sessions/{s}')
    finally:
        for n in ('node-a','node-b'): c.post('/api/control/nodes/'+n,headers=h,json={'enabled':True})

def test_timeout_retry_alternate_node(service):
    c,h,_=service
    try:
        c.post('/api/control/cache/clear',headers=h)
        for n in ('node-a','node-b'):
            c.post('/api/control/nodes/'+n,headers=h,json={'enabled':True,'delay_ms':4000 if n=='node-a' else 0})
        s=session(c,'bbb-flight')
        for seq in range(3): download(c,s,seq)
        events=c.get('/api/metrics').json()['events']
        assert any(e['event']=='failover' and e['node']=='node-a' for e in events)
        c.delete(f'/api/sessions/{s}')
    finally:
        c.post('/api/control/nodes/node-a',headers=h,json={'enabled':True,'delay_ms':0})

def test_concurrent_merge_isolation_and_disconnect(service):
    c,h,_=service
    async def run():
        async with httpx.AsyncClient(base_url=str(c.base_url),trust_env=False,timeout=20) as ac:
            await ac.post('/api/control/cache/clear',headers=h)
            await ac.post('/api/control/nodes/node-a',headers=h,json={'enabled':True,'delay_ms':200})
            await ac.post('/api/control/nodes/node-b',headers=h,json={'enabled':True,'delay_ms':200})
            ids=[(await ac.post('/api/sessions',json={'content_id':'bbb-meadow'})).json()['session_id'] for _ in range(5)]
            rows=await asyncio.gather(*(ac.get(f'/api/sessions/{s}/segments/0') for s in ids))
            assert all(r.status_code==200 for r in rows)
            assert any(r.headers['x-cache']=='COALESCED' for r in rows)
            await ac.post(f'/api/control/sessions/{ids[0]}/limit',headers=h,json={'kbps':180})
            states=[(await ac.get(f'/api/sessions/{s}')).json() for s in ids]
            assert states[0]['limit_kbps']==180 and all(s['limit_kbps']==0 for s in states[1:])
            for sid in ids: await ac.delete(f'/api/sessions/{sid}')
            s=(await ac.post('/api/sessions',json={'content_id':'bbb-meadow'})).json()['session_id']
            await ac.post(f'/api/control/sessions/{s}/limit',headers=h,json={'kbps':180})
            async with ac.stream('GET',f'/api/sessions/{s}/segments/0') as r:
                async for chunk in r.aiter_bytes(): break
            await asyncio.sleep(.3)
            state=(await ac.get(f'/api/sessions/{s}')).json()
            assert not state['busy']
            assert (await ac.post(f'/api/sessions/{s}/cancel')).status_code==200
            await ac.delete(f'/api/sessions/{s}')
    try: asyncio.run(run())
    finally:
        for n in ('node-a','node-b'): c.post('/api/control/nodes/'+n,headers=h,json={'enabled':True,'delay_ms':0})

def test_blocked_send_has_deadline():
    closed=[]
    async def test():
        async def chunks():
            try: yield b'x'
            finally: closed.append(True)
        async def send(message):
            if message['type']=='http.response.body': await asyncio.sleep(30)
        r=BoundedStream(chunks())
        with pytest.raises(TimeoutError): await r.stream_response(send)
    asyncio.run(test())
    assert closed

def test_disk_materials_match_manifest():
    catalog=json.loads((ROOT/'media'/'catalog.json').read_text(encoding='utf-8'))
    for film in catalog:
        for v in film['variants']:
            assert 'init.mp4' in v['files']
            for name,info in v['files'].items():
                for node in ('node-a','node-b'):
                    data=(ROOT/'media'/node/film['id']/v['id']/name).read_bytes()
                    assert len(data)==info['size'] and hashlib.sha256(data).hexdigest()==info['sha256']
