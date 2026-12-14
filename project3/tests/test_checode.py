import hashlib
import io
import json
import stat
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
import httpx
from fastapi.testclient import TestClient

from checode.processors import inspect_archive
from checode.server import create_app
from checode.store import Store, Conflict
from checode.worker import download_input
from checode.processors import ProgressWriter, child_entry
from checode.verdict import summarize
from pathlib import Path


def test_progress_sharing_violation_does_not_fail_analysis(tmp_path, monkeypatch):
    source=tmp_path/'input.zip'
    source.write_bytes(archive({'main.py':'print(1)'}))
    original=Path.replace
    def locked(path, target):
        if path.name=='progress.json.tmp':
            raise PermissionError(5, 'sharing violation')
        return original(path,target)
    monkeypatch.setattr(Path,'replace',locked)
    child_entry(str(source),['code'],[],str(tmp_path/'result.json'),str(tmp_path/'progress.json'),0)
    assert json.loads((tmp_path/'result.json').read_text(encoding='utf-8'))['result']['code']['issue_count']==0


def test_progress_throttles_and_recovers(tmp_path, monkeypatch):
    now=[10.0]
    monkeypatch.setattr('checode.processors.time.monotonic',lambda:now[0])
    writer=ProgressWriter(tmp_path/'progress.json')
    writer({'stage':'read','done':1})
    writer({'stage':'read','done':2})
    assert json.loads(writer.path.read_text())['done']==1
    now[0]+=1
    writer({'stage':'read','done':3})
    assert json.loads(writer.path.read_text())['done']==3


def test_inspection_verdict(tmp_path):
    path=tmp_path/'check.zip'
    path.write_bytes(archive({'main.py':'print(1)','README.md':'ready'}))
    assert summarize(inspect_archive(path,['code','package'],['readme']))['status']=='pass'
    assert summarize(inspect_archive(path,['package'],['tests']))['status']=='fail'
    path.write_bytes(archive({'main.py':'def :'}))
    assert summarize(inspect_archive(path,['code'],[]))['status']=='fail'
    assert summarize({'code':{'file_count':1,'files':[{'issues':[{'kind':'SKIPPED'}]}]}})['status']=='incomplete'
    assert summarize({'code':{'file_count':0,'files':[]}})['status']=='incomplete'


def test_archive_above_old_entry_limit(tmp_path):
    path = tmp_path/'many.zip'
    with zipfile.ZipFile(path, 'w') as z:
        for i in range(4100):
            z.writestr(f'project/docs/file-{i}.txt', 'sample')
    report = inspect_archive(path, ['package'], ['docs'])
    assert report['file_count'] == 4100
    assert report['package']['checks'][0]['present']


def test_stream_input_renews_and_checks_hash(tmp_path):
    raw = b'x' * (3 * 1024 * 1024 + 5)
    renewals = []
    def handler(request):
        if request.url.path.endswith('/input'):
            return httpx.Response(200, content=raw)
        renewals.append(json.loads(request.content))
        return httpx.Response(200, json={'expires': 9999999999})
    with httpx.Client(transport=httpx.MockTransport(handler), base_url='http://worker-test') as client:
        path = tmp_path/'input.zip'
        assert download_input(client, '/task', {'attempt':1}, {'input_hash':hashlib.sha256(raw).hexdigest()}, path, 0)
        assert path.read_bytes() == raw and len(renewals) == 4
        with pytest.raises(ValueError, match='摘要'):
            download_input(client, '/task', {'attempt':1}, {'input_hash':'bad'}, path, 5)


def test_stream_input_stops_when_lease_lost(tmp_path):
    def handler(request):
        return httpx.Response(200, content=b'x'*(2*1024*1024)) if request.url.path.endswith('/input') else httpx.Response(409)
    with httpx.Client(transport=httpx.MockTransport(handler), base_url='http://worker-test') as client:
        path=tmp_path/'input.zip'
        assert not download_input(client, '/task', {'attempt':1}, {'input_hash':'unused'}, path, 0)
        assert path.stat().st_size == 1024*1024


def test_upload_limit_2gb(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        token = client.post('/api/session').json()['token']
        headers = {'Authorization': 'Bearer '+token}
        # Real payload above the old 20 MiB limit must reach the task queue.
        response = client.post('/api/tasks', params={'request_id':'large-upload-001','name':'large.zip'},
                               headers=headers, content=b'x'*(21*1024*1024))
        assert response.status_code == 200
        # Test admission boundary without allocating another 2 GiB in the suite.
        for size, expected in [(2*1024*1024*1024,200),(2*1024*1024*1024+1,413)]:
            response = client.post('/api/tasks', params={'request_id':'boundary-'+str(size),'name':'boundary.zip'},
                                   headers={**headers,'Content-Length':str(size)},content=b'x')
            assert response.status_code == expected


def archive(files):
    target = io.BytesIO()
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, content in files.items(): z.writestr(name, content)
    return target.getvalue()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / 'data')


def submit(store, owner='owner', request='request001', content='hello', types=None, rules=None):
    path = store.root / 'inputs' / (hashlib.sha256(content.encode()).hexdigest() + '.zip')
    path.write_text(content)
    return store.submit(owner, request, 'test.zip', hashlib.sha256(content.encode()).hexdigest(), path, types or ['code'], rules or [])


def finish(store, task, result=None):
    return store.finish(task['id'], task['worker'], task['attempt'], task['lease_token'], result or {'ok': True})


def expire(store, task):
    with store.transaction() as db:
        db.execute('UPDATE tasks SET expires=0 WHERE id=?', (task['id'],))
    store.expire()


def test_concurrent_request_dedup(store):
    # One prepared immutable input, concurrent transactions compete on request_id.
    path = store.root / 'inputs' / 'same.zip'
    path.write_bytes(b'abc')
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: store.submit('u','same-request','same.zip','sha',path,['code'],[]), range(16)))
    assert len({r[0] for r in results}) == 1
    assert sum(not r[1] for r in results) == 1


def test_content_dedup_and_owner_isolation(store):
    first = submit(store)[0]
    assert submit(store, request='request002')[0] == first
    assert submit(store, owner='other')[0] != first
    with pytest.raises(Conflict): store.get(first, 'other')


def test_same_request_changed_config_conflict(store):
    submit(store)
    with pytest.raises(Conflict): submit(store, types=['package'])


def test_request_retry_after_checker_upgrade(store, monkeypatch):
    original, _ = submit(store)
    monkeypatch.setattr('checode.store.VERSION', 'next-checker-version')
    assert submit(store) == (original, True)
    assert submit(store, request='new-request')[0] != original
    with pytest.raises(Conflict):
        submit(store, content='changed')


def test_parallel_claim_and_lost_claim_response(store):
    task_id = submit(store)[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(lambda w: store.claim(w,w), ['A','B']))
    live = [c for c in claims if c]
    assert len(live) == 1
    assert store.claim(live[0]['worker'], 'same')['id'] == task_id
    assert store.get(task_id)['attempt'] == 1


def test_expired_attempt_cannot_renew_or_publish(store):
    task_id = submit(store)[0]
    old = store.claim('A','A')
    expire(store, old)
    new = store.claim('B','B')
    assert new['id'] == task_id and new['attempt'] == 2
    with pytest.raises(Conflict): store.heartbeat(task_id, 'A', 1, old['lease_token'], {})
    finish(store, new, {'winner': 'B'})
    with pytest.raises(Conflict): finish(store, old, {'winner': 'A'})
    final = store.get(task_id)
    assert json.loads(__import__('pathlib').Path(final['result_path']).read_text()) == {'winner':'B'}
    assert any(e['kind']=='RESULT_REJECTED' for e in store.public(final,True)['events'])


def test_expired_without_scanner_rejected(store):
    submit(store)
    task = store.claim('A','A')
    with store.transaction() as db: db.execute('UPDATE tasks SET expires=0')
    with pytest.raises(Conflict): finish(store,task)


def test_result_ack_loss_duplicate_and_conflict(store):
    submit(store)
    task = store.claim('A','A')
    assert not finish(store,task)['duplicate']
    assert finish(store,task)['duplicate']
    with pytest.raises(Conflict): finish(store,task,{'changed':True})
    events = store.public(store.get(task['id']),True)['events']
    assert sum(e['kind']=='SUCCEEDED' for e in events)==1


def test_cancel_running_and_new_request(store):
    first = submit(store)[0]
    task = store.claim('A','A')
    assert store.cancel(first,'owner') == 'CANCELLED'
    with pytest.raises(Conflict): finish(store,task)
    assert submit(store)[0] == first
    assert submit(store,request='new-request')[0] != first


def test_cancel_complete_race(store):
    task_id=submit(store)[0]
    task=store.claim('A','A')
    def complete():
        try: finish(store,task)
        except Conflict: pass
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs=[pool.submit(complete),pool.submit(store.cancel,task_id,'owner')]
        for job in jobs: job.result()
    result=store.get(task_id)
    assert result['state'] in ('SUCCEEDED','CANCELLED')
    assert bool(result['result_path']) == (result['state']=='SUCCEEDED')


def test_restart_preserves_lease_and_finished_result(store):
    task_id=submit(store)[0]
    task=store.claim('A','A')
    restarted=Store(store.root)
    restarted.heartbeat(task_id,'A',task['attempt'],task['lease_token'],{'done':1})
    finish(restarted,task)
    assert Store(store.root).get(task_id)['state']=='SUCCEEDED'
    assert submit(Store(store.root))[0]==task_id


def test_retry_exhaustion(store):
    task_id=submit(store)[0]
    for i in range(3):
        task=store.claim('A','A')
        expire(store,task)
    assert store.get(task_id)['state']=='FAILED'
    assert store.claim('B','B') is None


def test_processor_real_checks(tmp_path):
    path=tmp_path/'test.zip'
    path.write_bytes(archive({'project/README.md':'demo','project/main.py':'import os\nasync def run():\n    return 1\n',
                              'project/bad.py':'def broken(:','project/duplicate.txt':'demo','project/.venv/fake.py':'bad syntax!'}))
    result=inspect_archive(path,['code','package'],['readme','requirements','source','tests','docs'])
    assert result['project_root']=='project'
    assert result['code']['file_count']==2 and result['code']['issue_count']==1
    assert any(f['async_functions']==1 for f in result['code']['files'])
    assert result['package']['duplicates']
    assert result['package']['unnecessary']==['.venv/fake.py']
    assert not next(c for c in result['package']['checks'] if c['rule']=='tests')['present']


@pytest.mark.parametrize('name',['../escape.py','/root/file.py','C:/evil.py','dir\\evil.py'])
def test_unsafe_zip_paths(tmp_path,name):
    path=tmp_path/'bad.zip'
    raw=archive({name.replace('\\','/'):'x'})
    if '\\' in name:
        raw=raw.replace(name.replace('\\','/').encode(),name.encode())
    path.write_bytes(raw)
    with pytest.raises(ValueError): inspect_archive(path,['code'],[])


def test_symlink_zip(tmp_path):
    path=tmp_path/'link.zip'
    with zipfile.ZipFile(path,'w') as z:
        entry=zipfile.ZipInfo('link');entry.external_attr=(stat.S_IFLNK|0o777)<<16;z.writestr(entry,'../target')
    with pytest.raises(ValueError): inspect_archive(path,['code'],[])


def test_empty_and_oversized_source(tmp_path):
    path=tmp_path/'empty.zip';path.write_bytes(archive({}))
    assert inspect_archive(path,['code','package'],[])['file_count']==0
    path.write_bytes(archive({'main.py':'#'+('x'* (2*1024*1024))}))
    assert inspect_archive(path,['code'],[])['code']['files'][0]['issues'][0]['kind']=='SKIPPED'


def test_code_is_not_executed(tmp_path):
    output=tmp_path/'NEVER_CREATED'
    path=tmp_path/'code.zip';path.write_bytes(archive({'main.py':f"open({str(output)!r},'w').write('executed')"}))
    inspect_archive(path,['code'],[])
    assert not output.exists()


def test_api_auth_submit_report_and_escaping(tmp_path):
    app=create_app(tmp_path/'api')
    with TestClient(app) as client:
        token=client.post('/api/session').json()['token']
        headers={'Authorization':'Bearer '+token}
        payload=archive({'main.py':'print(1)'})
        response=client.post('/api/tasks',params={'request_id':'request001','name':'test.zip'},content=payload,headers=headers)
        assert response.status_code==200,response.text
        task_id=response.json()['task_id']
        assert client.get('/api/tasks/'+task_id).status_code==401
        other=client.post('/api/session').json()['token']
        assert client.get('/api/tasks/'+task_id,headers={'Authorization':'Bearer '+other}).status_code==404
        assert client.get('/api/admin/overview',headers=headers).status_code==401
        task=app.state.store.claim('A','A')
        finish(app.state.store,task,{'danger':'<script>alert(1)</script>'})
        downloaded=client.get('/api/tasks/'+task_id+'/download/html',headers=headers)
        assert downloaded.status_code==200
        assert '<script>alert' not in downloaded.text and '&lt;script&gt;' in downloaded.text
        assert client.get('/api/requests/request001',headers=headers).json()['task_id']==task_id
        changed=client.post('/api/tasks',params={'request_id':'request001','name':'test.zip','types':'code'},content=payload,headers=headers)
        assert changed.status_code==409


def test_rule_selection_is_respected(tmp_path):
    path=tmp_path/'only.zip';path.write_bytes(archive({'main.py':'x=1'}))
    report=inspect_archive(path,['package'],['source'])
    assert report['code'] is None
    assert report['package']['checks']==[{'rule':'source','present':True}]


def test_download_only_verified_python_repairs(tmp_path):
    app = create_app(tmp_path/'api')
    original = '\ufeffif "中" == "中"  # demo\r\n    pass\r\n'.encode('utf-8')
    corrected = original.replace(b'  # demo', b':  # demo')
    payload = archive({
        'project/src/main.py': original,
        'project/valid.py': 'print(1)\n',
        'project/still_invalid.py': 'if True\n    return 1\n',
        'project/context_error.py': 'return 1\n',
    })
    with TestClient(app) as client:
        owner = client.post('/api/session').json()['token']
        headers = {'Authorization': 'Bearer '+owner}
        params = {'request_id':'fix-example','name':'sample.zip','types':'code'}
        task_id = client.post('/api/tasks', params=params, content=payload, headers=headers).json()['task_id']
        task = app.state.store.claim('test-worker', 'Test Worker')
        source = Path(task['input_path'])
        report = inspect_archive(source, ['code'], [])
        assert report['code']['issue_count'] == 3
        assert [edit['archive_path'] for edit in report['code']['repairs']] == ['project/src/main.py']
        finish(app.state.store, task, report)

        url = f'/api/tasks/{task_id}/download/repair'
        other = client.post('/api/session').json()['token']
        assert client.get(url, headers={'Authorization': 'Bearer '+other}).status_code == 404
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        assert response.headers['content-type'] == 'application/zip'
        with zipfile.ZipFile(io.BytesIO(response.content)) as result:
            assert result.namelist() == ['project/src/main.py']
            assert result.read('project/src/main.py') == corrected
        assert source.read_bytes() == payload
