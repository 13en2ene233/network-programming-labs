import os
import hashlib
import pytest
from fastapi.testclient import TestClient
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')


def test_trace_to_raw_response_and_actual_sql():
    from backend.main import app
    from backend.database import engine
    with TestClient(app) as c:
        job=c.get('/api/jobs?city=杭州&page_size=1').json()['items'][0]
        response=c.get(f'/api/jobs/{job["id"]}/raw')
        assert response.status_code==200
        trace=response.json()
        assert trace['job']['raw_record_id']==trace['raw_record']['id']
        assert trace['job']['source_job_id']==trace['raw_record']['raw_json']['job_id']
        assert trace['collection_run']['id']==trace['raw_request']['collection_run_id']
        file=c.get(f'/api/trace/requests/{trace["raw_request"]["id"]}/file')
        assert file.status_code==200
        assert hashlib.sha256(file.content).hexdigest()==trace['raw_request']['response_hash']
        result=c.get('/api/stats/cities?city=杭州').json()
        with engine.connect() as db:
            actual=[dict(r) for r in db.exec_driver_sql(result['evidence']['sql'],result['evidence']['parameters']).mappings()]
        assert actual==result['items']==result['evidence']['results']
