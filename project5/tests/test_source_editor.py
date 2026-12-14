import json
from fastapi.testclient import TestClient
from source_api.app import create_app

def test_source_edits_persist_and_preserve_ids(tmp_path):
    path=tmp_path/'jobs.json'
    rows=[{'job_id':'A','title':'Old','salary':'10K-20K'},{'job_id':'A','title':'duplicate'}]
    with TestClient(create_app(rows,data_path=path)) as c:
        original=c.get('/editor/jobs/A').json()
        record={**original['record'],'salary':'20K-30K'}
        body={'record':record,'expected_hash':original['content_hash']}
        assert c.put('/editor/jobs/A',json=body,headers={'Origin':'https://other.example'}).status_code==403
        assert c.put('/editor/jobs/A',json={**body,'record':{**record,'job_id':'B'}}).status_code==422
        assert c.put('/editor/jobs/A',json=body).json()['affected_records']==2
        assert c.put('/editor/jobs/A',json=body).status_code==409
        assert all(r['salary']=='20K-30K' for r in c.get('/jobs').json()['data'])
        assert c.post('/editor/jobs',json={'record':record}).status_code==409
        assert c.post('/editor/jobs',json={'record':{**record,'job_id':'B'}}).status_code==201
        assert c.get('/').json()['total']==3
        assert len(json.loads(path.read_text(encoding='utf-8')))==3
    with TestClient(create_app(data_path=path)) as c:
        assert c.get('/editor/jobs/B').json()['record']['salary']=='20K-30K'

def test_failed_save_keeps_memory_and_file(tmp_path,monkeypatch):
    path=tmp_path/'jobs.json'
    path.write_text('[{"job_id":"A"}]',encoding='utf-8')
    with TestClient(create_app(data_path=path),raise_server_exceptions=False) as c:
        def fail(*args): raise OSError('disk unavailable')
        monkeypatch.setattr('source_api.app.persist',fail)
        assert c.post('/editor/jobs',json={'record':{'job_id':'B'}}).status_code==500
        assert c.get('/').json()['total']==1
        assert json.loads(path.read_text())==[{'job_id':'A'}]
