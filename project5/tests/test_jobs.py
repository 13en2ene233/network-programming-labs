import os
import pytest
from fastapi.testclient import TestClient
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')


def test_filters_pagination_and_detail():
    from backend.main import app
    with TestClient(app) as c:
        args={'city':'杭州','skill':'Python','salary_min':15000,'page_size':7}
        response=c.get('/api/jobs',params=args)
        assert response.status_code==200
        first=response.json()
        assert len(first['items'])==7
        assert all(j['city']=='杭州' and 'Python' in j['skills'] and j['salary_min']>=15000 for j in first['items'])
        second=c.get('/api/jobs',params={**args,'page':2}).json()
        assert not set(j['id'] for j in first['items']) & set(j['id'] for j in second['items'])
        job=c.get('/api/jobs/'+str(first['items'][0]['id'])).json()
        assert job['title']
        assert c.get('/api/jobs/999999999').status_code==404
        assert c.get('/api/jobs?page=0').status_code==422
        assert c.get('/api/jobs?date_from=2026-10-01&date_to=2026-01-01').status_code==422
        assert c.get('/api/jobs',params={'keyword':"' OR 1=1 --"}).json()['total']==0
