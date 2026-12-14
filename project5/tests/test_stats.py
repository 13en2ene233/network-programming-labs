import os
import pytest
from fastapi.testclient import TestClient
pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='需真实 MySQL')


def test_statistics_match_filtered_jobs_and_sql():
    from backend.main import app
    with TestClient(app) as c:
        summary=c.get('/api/stats/summary',params={'city':'杭州'} )
        assert summary.status_code==200
        summary=summary.json()
        jobs=c.get('/api/jobs?city=杭州').json()
        assert summary['total_jobs']==jobs['total']
        cities=c.get('/api/stats/cities?city=杭州').json()
        assert cities['items']==[{'name':'杭州','value':jobs['total']}]
        assert '杭州' in cities['evidence']['parameters'].values()
        salaries=c.get('/api/stats/salary?city=杭州').json()
        assert sum(x['value'] for x in salaries['items'])==summary['valid_salary_jobs']
        trend=c.get('/api/stats/trend?city=杭州').json()
        assert sum(x['value'] for x in trend['items'])<=jobs['total']
        assert len(c.get('/api/stats/skills').json()['items'])==10
        assert c.get('/api/stats/nope').status_code==404
