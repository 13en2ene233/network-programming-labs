import os
import pytest
from fastapi.testclient import TestClient
pytestmark = pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')


def test_admin_exposes_real_evidence(monkeypatch):
    from backend.main import app
    from backend.routers.auth import require_admin, current_user
    from types import SimpleNamespace
    monkeypatch.setitem(app.dependency_overrides, require_admin, lambda: SimpleNamespace(is_admin=True))
    monkeypatch.setitem(app.dependency_overrides, current_user, lambda: SimpleNamespace(is_admin=True))
    with TestClient(app) as client:
        assert client.get('/admin').status_code==200
        state=client.get('/api/admin/overview').json()
        assert state['runs'][0]['raw_record_count']==50000
        run=state['runs'][0]['id']
        logs=client.get('/api/admin/requests',params={'run_id':run,'failures':True}).json()
        assert {r['failure_reason'] for r in logs['items']}=={'timeout','rate_limited','http_503'}
        raw=client.get('/api/admin/raw-records',params={'run_id':run}).json()['items'][0]
        trace=client.get(f'/api/admin/raw-records/{raw["id"]}').json()
        assert trace['source']['name']=='student_generated_job_dataset'
        assert trace['raw_record']['raw_json']
        issues=client.get('/api/admin/quality',params={'run_id':run}).json()
        assert issues['total']>0
