"""Exercise the actual shipped launcher, not just its start_services helper."""
from datetime import datetime
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import httpx

ROOT=Path(__file__).resolve().parents[1]

def until(operation,timeout=20):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        try:
            value=operation()
            if value: return value
        except (httpx.HTTPError,ValueError,KeyError): pass
        time.sleep(.1)
    raise AssertionError('Condition did not become true before deadline')

def test_shipped_supervisor_preserves_proxy_and_recovers_origin():
    logs=ROOT/'logs'/('supervisor-test-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
    logs.mkdir(parents=True,exist_ok=True)
    command=[sys.executable,str(ROOT/'run.py'),'--port','18301','--node-a','19301','--node-b','19302','--log-dir',str(logs)]
    with (logs/'launcher.log').open('w',encoding='utf-8') as output:
        launcher=subprocess.Popen(command,cwd=ROOT,stdout=output,stderr=output,
                                  creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        with httpx.Client(trust_env=False,timeout=3) as client:
            base='http://127.0.0.1:18301'
            proxy=until(lambda:client.get(base+'/health').json())
            assert proxy['app']=='frame-project1' and proxy['role']=='proxy'
            origin=client.get('http://127.0.0.1:19301/health').json()
            assert origin['app']=='frame-project1' and origin['role']=='node-a'
            sid=client.post(base+'/api/sessions',json={'content_id':'bbb-meadow'}).json()['session_id']
            # PID comes from this test's fresh service on its reserved origin port.
            os.kill(origin['pid'],signal.SIGTERM)
            time.sleep(.5)
            assert launcher.poll() is None
            assert client.get(base+'/health').json()['pid']==proxy['pid']
            r=client.get(base+f'/api/sessions/{sid}/segments/0')
            assert r.status_code==200 and r.headers['x-node']=='node-b'
            recovered=until(lambda:client.get('http://127.0.0.1:19301/health').json())
            assert recovered['pid']!=origin['pid']
            assert client.get(base+'/health').json()['pid']==proxy['pid']
            assert client.get(base+f'/api/sessions/{sid}').status_code==200
            events=[json.loads(line) for line in (logs/'supervisor.jsonl').read_text().splitlines()]
            assert any(e['event']=='origin_exited' for e in events)
            assert any(e['event']=='origin_restarted' for e in events)
    finally:
        (logs/'stop.request').write_text('stop',encoding='utf-8')
        try: launcher.wait(timeout=15)
        except subprocess.TimeoutExpired:
            launcher.terminate();launcher.wait(timeout=5)
    assert launcher.returncode==0

