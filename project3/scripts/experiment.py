"""Real HTTP/process acceptance. Isolated ports/data; all measurements are observed."""
import concurrent.futures
import argparse
import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from checode.store import Store
from checode.server import load_keys


def make_zip(tag, count=4, broken=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('project/README.md',f'Checode experiment {tag}')
        z.writestr('project/requirements.txt','')
        z.writestr('project/docs/design.md','Design '+tag)
        z.writestr('project/tests/test_main.py','def test_ok():\n    assert 2 + 2 == 4\n')
        for i in range(count): z.writestr(f'project/module_{i}.py', f'import math\nVALUE = {i}\ndef value():\n    return VALUE\n')
        if broken:
            z.writestr('project/bad.py','def bad(:\n')
            z.writestr('project/__pycache__/unused.pyc',b'cache')
    return buffer.getvalue()


def main(only=None):
    prefix = f'{only}-demo-' if only else 'experiment-'
    folder = ROOT/'logs'/(prefix+time.strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:5])
    folder.mkdir(parents=True)
    data = folder/'data'
    port = 18103
    if only:
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    all_processes, streams, workers, rows = [], [], {}, []
    env={**os.environ,'CHECODE_DATA':str(data),'CHECODE_LEASE':'3','PYTHONIOENCODING':'utf-8'}
    env.pop('CHECODE_WORKER_KEY', None)
    keys = load_keys(Store(data).root)
    def start(args,name):
        stream=(folder/(name+'-'+uuid.uuid4().hex[:5]+'.log')).open('w',encoding='utf-8')
        streams.append(stream)
        p=subprocess.Popen([sys.executable,*args],cwd=ROOT,env=env,stdout=stream,stderr=stream)
        all_processes.append(p)
        return p
    def stop(p):
        if p.poll() is None:
            if os.name=='nt': subprocess.run(['taskkill','/PID',str(p.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            else:p.terminate()
            p.wait(timeout=10)
    client=httpx.Client(base_url=base,timeout=15,trust_env=False)
    def start_server():
        p=start(['-m','uvicorn','checode.server:create_app','--factory','--host','127.0.0.1','--port',str(port)],'coordinator')
        for _ in range(80):
            try:
                if client.get('/api/admin/overview', headers=headers(keys['admin'])).status_code==200:return p
            except httpx.HTTPError:pass
            if p.poll() is not None:raise RuntimeError('coordinator failed')
            time.sleep(.1)
        raise TimeoutError('coordinator startup')
    def start_workers(delay=0):
        for name in ('Worker-A','Worker-B'):
            workers[name]=start(['-m','checode.worker','--url',base,'--data',str(data),'--label',name,'--experiment-delay',str(delay)],name)
    def stop_workers():
        for p in workers.values():stop(p)
        workers.clear()
    def headers(token):return {'Authorization':'Bearer '+token}
    def submit(token,payload,request=None,types='code,package',endpoint=client):
        r=endpoint.post('/api/tasks',params={'request_id':request or uuid.uuid4().hex,'name':'project.zip','types':types},content=payload,headers=headers(token))
        r.raise_for_status();return r.json()
    def task(token,tid):
        r=client.get('/api/tasks/'+tid,headers=headers(token));r.raise_for_status();return r.json()
    def wait(token,tid,state=None,timeout=100):
        start_at=time.monotonic()
        while time.monotonic()-start_at<timeout:
            try:t=task(token,tid)
            except httpx.HTTPError:time.sleep(.15);continue
            if state and t['state']==state:return t
            if not state and t['state'] in ('SUCCEEDED','FAILED','CANCELLED'):return t
            time.sleep(.15)
        raise TimeoutError(tid)
    def record(name,started,**fields):
        row={'scenario':name,'passed':True,'elapsed_seconds':round(time.monotonic()-started,3),**fields}
        rows.append(row)
        with (folder/'measurements.jsonl').open('a',encoding='utf-8') as f:f.write(json.dumps(row,ensure_ascii=False)+'\n')
        print(json.dumps(row,ensure_ascii=False),flush=True)

    def show(snapshot, markers=()):
        events = sorted([*snapshot['events'], *markers], key=lambda event: event['at'])
        if only:
            print(json.dumps({'demo': 'progress', 'task_id': snapshot['id'], 'state': snapshot['state'],
                              'events': events}, ensure_ascii=False), flush=True)
        return events

    def verify_recovered_report(user, tid, final):
        assert final['state'] == 'SUCCEEDED' and final['attempt'] == 2
        assert sum(event['kind'] == 'SUCCEEDED' for event in final['events']) == 1
        result = client.get('/api/tasks/' + tid + '/report', headers=headers(user))
        result.raise_for_status()
        report_task = result.json()['task']
        assert report_task['id'] == tid and report_task['result_hash'] == final['result_hash']

    def observe_recovery(user, tid, previous, markers):
        event_count = len(previous['events'])
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            final = task(user, tid)
            if len(final['events']) != event_count:
                show(final, markers)
                event_count = len(final['events'])
            if final['state'] in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
                return final
            time.sleep(.25)
        raise TimeoutError('恢复任务超时')

    def worker_exit(user):
        started = time.monotonic()
        start_workers(.04)
        tid = submit(user, make_zip('kill-worker', 65))['task_id']

        running = wait(user, tid, 'RUNNING', timeout=25)
        show(running)
        victim = next(name for name in workers if running['worker'].startswith(name + '-'))
        killed_at = time.monotonic()
        stop(workers.pop(victim))
        exited = {'at': time.time(), 'attempt': running['attempt'], 'kind': 'WORKER_EXITED',
                  'detail': f'{victim} 进程已终止，等待本轮租约到期'}
        markers = [exited]
        show(running, markers)
        final = observe_recovery(user, tid, running, markers)
        verify_recovered_report(user, tid, final)
        assert final['worker'] != running['worker']
        record('real_worker_process_killed', started, task_id=tid, killed_worker=victim,
               recovery_to_completion_seconds=round(time.monotonic()-killed_at, 3),
               attempts=final['attempt'], result_hash=final['result_hash'], events=show(final, markers))

    def coordinator_restart(user, coordinator):
        started = time.monotonic()
        start_workers(.025)
        request_id = uuid.uuid4().hex
        tid = submit(user, make_zip('restart-center', 80), request_id)['task_id']
        running = wait(user, tid, 'RUNNING', timeout=25)
        show(running)

        stop(coordinator)
        stopped_at = time.monotonic()
        markers = [{'at': time.time(), 'attempt': running['attempt'], 'kind': 'COORDINATOR_STOPPED',
                    'detail': '演示协调器进程已退出，查询和心跳暂时中断'}]
        show(running, markers)
        # Outlast the demo's three-second lease so the recovery is observable.
        time.sleep(3.4)
        restart_started_at = time.time()
        start_server()
        markers.append({'at': restart_started_at, 'attempt': 0, 'kind': 'COORDINATOR_RESTARTED',
                        'detail': '启动新协调器进程，已确认同一 SQLite 数据库可查'})
        recovered = task(user, tid)
        show(recovered, markers)
        final = observe_recovery(user, tid, recovered, markers)
        verify_recovered_report(user, tid, final)
        mapping = client.get('/api/requests/' + request_id, headers=headers(user))
        mapping.raise_for_status()
        assert mapping.json()['task_id'] == tid
        record('coordinator_process_restart', started, task_id=tid, attempts=final['attempt'],
               recovery_to_completion_seconds=round(time.monotonic()-stopped_at, 3),
               result_hash=final['result_hash'], events=show(final, markers))

    proxy=None
    try:
        coordinator=start_server()
        internal=headers(keys['worker'])
        if only:
            session = client.post('/api/session')
            session.raise_for_status()
            user = session.json()['token']
            if only == 'worker-exit':
                worker_exit(user)
            else:
                coordinator_restart(user, coordinator)
            return
        tokens=[client.post('/api/session').json()['token'] for _ in range(5)]
        user=tokens[0]
        start_workers(.005)
        started=time.monotonic()
        def lane(pair):
            n,tok=pair
            return [(tok,submit(tok,make_zip(f'client{n}-file{i}',8,broken=i==1))['task_id']) for i in range(3)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            batches=list(pool.map(lane,enumerate(tokens)))
        submitted=[item for batch in batches for item in batch]
        completed=[]
        for tok,tid in submitted:
            t=wait(tok,tid);assert t['state']=='SUCCEEDED',t
            report=client.get('/api/tasks/'+tid+'/report',headers=headers(tok)).json()
            assert report['report']['code'] is not None and report['report']['package'] is not None
            completed.append(t)
        assert len({t['worker'] for t in completed})>=2
        assert client.get('/api/tasks/'+submitted[0][1],headers=headers(tokens[1])).status_code==404
        record('five_clients_fifteen_files',started,task_count=len(completed),workers=sorted({t['worker'] for t in completed}),
               completion_seconds=[round(t['updated']-t['created'],3) for t in completed])
        stop_workers()
        started=time.monotonic();payload=make_zip('dedup');rid=uuid.uuid4().hex
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:submit(user,payload,rid),range(12)))
        assert len({r['task_id'] for r in results})==1
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            content=list(pool.map(lambda _:submit(user,payload),range(12)))
        assert all(r['task_id']==results[0]['task_id'] for r in content)
        tid=results[0]['task_id']
        record('request_and_content_dedup',started,requests=24,unique_tasks=1,task_id=tid)
        # Cancel this queued task so manual claim scenarios have an empty queue.
        assert client.post('/api/tasks/'+tid+'/cancel',headers=headers(user)).json()['state']=='CANCELLED'
        # Proxy forwards request, obtains actual server response, then drops the downstream socket.
        drop={'path':'/api/tasks','remaining':1}
        class Proxy(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
                with httpx.Client(base_url=base,trust_env=False,timeout=15) as upstream:
                    response=upstream.post(self.path,content=raw,headers={'Authorization':self.headers.get('Authorization',''),'Content-Type':self.headers.get('Content-Type','application/json')})
                if self.path.split('?')[0]==drop['path'] and drop['remaining']:
                    drop['remaining']-=1
                    self.close_connection=True
                    self.connection.shutdown(socket.SHUT_RDWR);self.connection.close();return
                self.send_response(response.status_code)
                self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(response.content)));self.end_headers();self.wfile.write(response.content)
        proxy=ThreadingHTTPServer(('127.0.0.1',18104),Proxy)
        threading.Thread(target=proxy.serve_forever,daemon=True).start()
        with httpx.Client(base_url='http://127.0.0.1:18104',timeout=10,trust_env=False) as downstream:
            started=time.monotonic();rid=uuid.uuid4().hex;payload=make_zip('lost-submit')
            try:submit(user,payload,rid,endpoint=downstream);raise AssertionError('response was not dropped')
            except httpx.RemoteProtocolError:pass
            resolved=submit(user,payload,rid)
            assert resolved['reused']
            tid=resolved['task_id'];record('submit_response_dropped',started,task_id=tid)
            lease=client.post('/internal/claim',headers=internal,json={'worker':'manual-A','label':'Manual A'}).json()['task']
            assert lease['id']==tid
            credentials={'worker':'manual-A','attempt':lease['attempt'],'token':lease['lease_token']}
            report={'proof':'only one accepted result'}
            finish_path='/internal/tasks/'+tid+'/finish'
            drop.update(path=finish_path,remaining=1)
            started=time.monotonic()
            try:
                downstream.post(finish_path,headers=internal,json={**credentials,'result':report})
                raise AssertionError('response was not dropped')
            except httpx.RemoteProtocolError:pass
            r=client.post(finish_path,headers=internal,json={**credentials,'result':report});assert r.json()['duplicate']
            t=task(user,tid);assert sum(e['kind']=='SUCCEEDED' for e in t['events'])==1
            record('finish_confirmation_dropped',started,task_id=tid,accepted_results=1)
        started=time.monotonic();tid=submit(user,make_zip('stale-result'))['task_id']
        old=client.post('/internal/claim',headers=internal,json={'worker':'late-A','label':'Late A'}).json()['task']
        assert old['id']==tid
        time.sleep(3.3)
        new=client.post('/internal/claim',headers=internal,json={'worker':'fresh-B','label':'Fresh B'}).json()['task']
        assert new['id']==tid and new['attempt']==old['attempt']+1
        def send_result(lease,worker,value):return client.post('/internal/tasks/'+tid+'/finish',headers=internal,json={'worker':worker,'attempt':lease['attempt'],'token':lease['lease_token'],'result':{'value':value}})
        assert send_result(new,'fresh-B','NEW').status_code==200
        before=task(user,tid)['result_hash']
        assert send_result(old,'late-A','OLD').status_code==409
        assert task(user,tid)['result_hash']==before
        record('late_result_fenced',started,task_id=tid,old_attempt=old['attempt'],accepted_attempt=new['attempt'])
        worker_exit(user)
        stop_workers()
        coordinator_restart(user, coordinator)
        started=time.monotonic();tid=submit(user,make_zip('cancel-running',100))['task_id']
        wait(user,tid,'RUNNING')
        assert client.post('/api/tasks/'+tid+'/cancel',headers=headers(user)).json()['state']=='CANCELLED'
        time.sleep(1.5);assert task(user,tid)['state']=='CANCELLED'
        assert client.get('/api/tasks/'+tid+'/report',headers=headers(user)).status_code==409
        record('cancel_running_task',started,task_id=tid)
        started=time.monotonic();tid=submit(user,b'not a zip') ['task_id'];final=wait(user,tid)
        assert final['state']=='FAILED' and final['attempt']==1
        record('invalid_zip_failure',started,task_id=tid,reason=final['error'])
        # Persist a sanitized audit snapshot; no access tokens or lease secrets.
        store=Store(data)
        with store.connect() as db:
            snapshots=[store.public(dict(r),True) for r in db.execute('SELECT * FROM tasks ORDER BY created').fetchall()]
        (folder/'tasks-audit.json').write_text(json.dumps(snapshots,ensure_ascii=False,indent=2),encoding='utf-8')
        (folder/'summary.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
        lines=['# Checode 真实 HTTP 与进程故障实验','', '测试环境：本机 5 个独立用户凭据，两个真实 Worker 进程；租约缩短为 3 秒以加快故障实验。正常启动使用 15 秒租约。',
               '实验使用明确的文件处理延迟，耗时不能作为正常吞吐性能。未代表第二台物理设备验证。','', '| 场景 | 通过 | 耗时（秒） |','|---|---|---|']
        lines += [f"| {r['scenario']} | 是 | {r['elapsed_seconds']} |" for r in rows]
        lines += ['', '详细计时：measurements.jsonl；任务状态与轮次：tasks-audit.json；各进程日志见本目录。',
                  'data 包含实验数据库和内部凭据，仅供本机复查，不放入公开提交包。']
        (folder/'report.md').write_text('\n'.join(lines),encoding='utf-8')
        print('REPORT='+str(folder),flush=True)
    finally:
        if proxy:proxy.shutdown();proxy.server_close()
        for process in reversed(all_processes):stop(process)
        for stream in streams:stream.close()
        client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--worker-exit-only', dest='only', action='store_const', const='worker-exit')
    modes.add_argument('--coordinator-restart-only', dest='only', action='store_const', const='coordinator-restart')
    main(parser.parse_args().only)
