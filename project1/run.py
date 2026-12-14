"""Local three-process supervisor. Ctrl+C stops only the children it created."""
import argparse
from collections import deque
from datetime import datetime, timezone
import json
import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import webbrowser
import httpx

ROOT=Path(__file__).resolve().parent
APP_ID='frame-project1'

def spawn_service(role, port, node_a, node_b, logs, token):
    env=os.environ.copy()
    env.update(CINEMA_ROLE=role,CINEMA_ADMIN_TOKEN=token,NODE_A_URL=f'http://127.0.0.1:{node_a}',
        NODE_B_URL=f'http://127.0.0.1:{node_b}',CINEMA_LOG_DIR=str(logs),PYTHONUTF8='1',
        CINEMA_INSTANCE=hashlib.sha256(token.encode()).hexdigest()[:16])
    with (logs/f'{role}-console.log').open('a',encoding='utf-8') as out:
        return subprocess.Popen([sys.executable,'-m','uvicorn','cinema.server:app','--host','127.0.0.1',
            '--port',str(port),'--no-access-log','--log-level','warning'],cwd=ROOT,env=env,stdout=out,stderr=out,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))

def start_services(port=8101,node_a=9201,node_b=9202,logdir=None):
    if len({port,node_a,node_b})!=3:
        raise RuntimeError('Proxy and origin ports must be distinct.')
    for p in (port,node_a,node_b):
        with socket.socket() as sock:
            try: sock.bind(('127.0.0.1',p))
            except OSError: raise RuntimeError(f'Port {p} is already in use; no existing service was stopped.')
    if not (ROOT/'media'/'catalog.json').exists():
        raise RuntimeError('Media missing: run scripts/prepare_media.py first.')
    logs=Path(logdir or ROOT/'logs'/'live'); logs.mkdir(parents=True,exist_ok=True)
    token=secrets.token_urlsafe(32)
    children=[]
    try:
        for role,p in [('node-a',node_a),('node-b',node_b),('proxy',port)]:
            child=spawn_service(role,p,node_a,node_b,logs,token)
            children.append(child)
            for _ in range(100):
                if child.poll() is not None: raise RuntimeError(f'{role} failed; see {logs}')
                try:
                    r=httpx.get(f'http://127.0.0.1:{p}/health',timeout=.3,trust_env=False)
                    health=r.json()
                    if r.status_code==200 and health.get('app')==APP_ID and health.get('role')==role and health.get('instance')==hashlib.sha256(token.encode()).hexdigest()[:16]: break
                except (httpx.HTTPError,ValueError): pass
                time.sleep(.1)
            else: raise RuntimeError(f'{role} startup timed out')
    except BaseException:
        stop_services(children)
        raise
    return children,token

def stop_services(children):
    for child in reversed(children):
        if child.poll() is None: child.terminate()
    for child in children:
        try: child.wait(timeout=5)
        except subprocess.TimeoutExpired: child.kill(); child.wait()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--stop',action='store_true')
    parser.add_argument('--port',type=int,default=8101)
    parser.add_argument('--node-a',type=int,default=9201)
    parser.add_argument('--node-b',type=int,default=9202)
    parser.add_argument('--log-dir',type=Path,default=ROOT/'logs'/'live')
    args=parser.parse_args()
    logs=args.log_dir.resolve()
    stop_file=logs/'stop.request'
    if args.stop:
        stop_file.parent.mkdir(parents=True,exist_ok=True)
        stop_file.write_text('stop',encoding='utf-8')
        print('Stop request sent to the FRAME supervisor.');return
    if args.open:
        try:
            r=httpx.get(f'http://127.0.0.1:{args.port}/health',timeout=1,trust_env=False)
            if r.status_code==200 and r.json().get('role')=='proxy' and r.json().get('app')==APP_ID:
                webbrowser.open(f'http://127.0.0.1:{args.port}')
                print('Existing FRAME service opened.');return
        except (httpx.HTTPError,ValueError): pass
    children,token=start_services(args.port,args.node_a,args.node_b,logs)
    stop_file.unlink(missing_ok=True)
    print(f'FRAME cinema is ready: http://127.0.0.1:{args.port}',flush=True)
    print('Close this window or press Ctrl+C to stop these three services.',flush=True)
    if args.open: webbrowser.open(f'http://127.0.0.1:{args.port}')
    retry_times=[deque(),deque()]
    restart_at=[None,None]
    def event(kind,**fields):
        row={'time':datetime.now(timezone.utc).isoformat(),'event':kind,**fields}
        with (logs/'supervisor.jsonl').open('a',encoding='utf-8') as f:
            f.write(json.dumps(row)+'\n')
    try:
        # A failed origin must never tear down the healthy origin or the proxy.
        while children[2].poll() is None and not stop_file.exists():
            now=time.monotonic()
            for i,role,p in [(0,'node-a',args.node_a),(1,'node-b',args.node_b)]:
                while retry_times[i] and now-retry_times[i][0]>60: retry_times[i].popleft()
                if children[i].poll() is None:
                    restart_at[i]=None
                    continue
                if restart_at[i] is None:
                    restart_at[i]=now+2
                    event('origin_exited',node=role,pid=children[i].pid,exit_code=children[i].returncode)
                if now>=restart_at[i] and len(retry_times[i])<3:
                    retry_times[i].append(now)
                    try:
                        children[i]=spawn_service(role,p,args.node_a,args.node_b,logs,token)
                        event('origin_restarted',node=role,pid=children[i].pid)
                        restart_at[i]=None
                    except OSError as exc:
                        event('origin_restart_failed',node=role,error=str(exc))
                        restart_at[i]=now+2
            time.sleep(.2)
        if children[2].poll() is not None:
            event('proxy_exited',exit_code=children[2].returncode)
    except KeyboardInterrupt: pass
    finally:
        stop_services(children)
        stop_file.unlink(missing_ok=True)

if __name__=='__main__': main()
