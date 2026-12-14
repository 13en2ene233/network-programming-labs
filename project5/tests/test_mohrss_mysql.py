"""Read real MySQL samples; no remote HTTP. Requires prior offline sample load."""
import os
import statistics
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select,func

pytestmark=pytest.mark.skipif(os.getenv('JOBLENS_MYSQL_TESTS')!='1',reason='requires local MySQL')


def test_live_sample_api_scope_filters_statistics_and_trace():
    from backend.main import app
    from backend.database import Session
    from backend.models import Job,JobSkill,Source
    from backend.services.queries import active_job
    with TestClient(app) as c, Session() as db:
        jobs=c.get('/api/jobs?page_size=100').json()
        assert jobs['total']==len(jobs['items'])==60
        rows=jobs['items']
        assert len({r['source_job_id'] for r in rows})==60
        assert all(all(r[k] is None for k in ('salary_max','salary_months','publish_date','experience_level','description')) for r in rows)
        assert db.scalar(select(func.count()).select_from(JobSkill).join(Job).where(active_job()))==0
        first=c.get('/api/jobs?page=1&page_size=7').json()
        second=c.get('/api/jobs?page=2&page_size=7').json()
        assert len(first['items'])==len(second['items'])==7
        assert not {r['id'] for r in first['items']} & {r['id'] for r in second['items']}
        checks=[{'region':rows[0]['region_name']},{'job_type':'全职'},
                {'job_category':rows[0]['job_category']},{'education':'大学专科'},
                {'title':'厨师'},{'keyword':rows[0]['company']},
                {'salary_min_from':3000,'salary_min_to':4000}]
        for query in checks:
            result=c.get('/api/jobs',params={**query,'page_size':100}).json()
            kpi=c.get('/api/stats/summary',params=query).json()
            assert result['total']==kpi['total_jobs']
            vals=[r['salary_min'] for r in result['items'] if r['salary_valid']]
            assert kpi['median_salary_min']==(statistics.median(vals) if vals else None)
        filtered=c.get('/api/jobs',params={'salary_min_from':3000,'salary_min_to':4000,'page_size':100}).json()
        assert all(3000<=r['salary_min']<=4000 for r in filtered['items'])
        summary=c.get('/api/stats/summary').json()
        assert summary['median_salary_min']==statistics.median([r['salary_min'] for r in rows])
        assert 'average_salary' not in summary
        for kind in ('regions','categories','salary'):
            payload=c.get('/api/stats/'+kind).json()
            assert payload['evidence']['sql'] and payload['evidence']['parameters']
            if kind!='categories': assert sum(i['value'] for i in payload['items'])==60
        for bucket in c.get('/api/stats/salary').json()['items']:
            assert c.get('/api/jobs',params={'salary_bucket':bucket['name']}).json()['total']==bucket['value']
        for field in ('skill','experience','date_from','salary_max'):
            assert c.get('/api/jobs',params={field:'1'}).status_code==422
        assert c.get('/api/stats/trend').status_code==404
        assert c.get('/api/jobs',params={'keyword':"' OR 1=1 --"}).json()['total']==0
        assert c.get('/api/stats/summary',params={'title':'__no_such_job__'}).json()['median_salary_min'] is None
        for row in rows:
            trace=c.get(f"/api/jobs/{row['id']}/raw").json()
            assert str(trace['raw_record']['raw_json']['acb200'])==row['source_job_id']
            assert trace['source']['name']=='mohrss'
            assert trace['raw_request']['evidence_kind']=='redacted_snapshot'
        req=trace['raw_request']
        file=c.get(f"/api/trace/requests/{req['id']}/file")
        assert file.status_code==200 and file.headers['X-Evidence-Kind']=='redacted_snapshot'
        old=db.scalar(select(Job.id).where(~active_job()).limit(1))
        if old:
            assert c.get(f'/api/jobs/{old}').status_code==404
            assert c.get(f'/api/jobs/{old}/raw').status_code==404


def test_admin_offline_boundary_and_source_counts(monkeypatch):
    from backend.main import app
    from backend.routers.auth import require_admin
    import httpx
    async def prohibited(*args,**kwargs):
        raise AssertionError('Source HTTP request forbidden')
    monkeypatch.setattr(httpx.AsyncClient,'get',prohibited)
    app.dependency_overrides[require_admin]=lambda: object()
    try:
        with TestClient(app) as c:
            src=c.get('/api/admin/source').json()
            assert src['local_raw_count']==src['local_job_count']==60
            assert src['declared_total']!=src['local_raw_count']
            assert src['network_enabled'] is False
            assert c.post('/api/admin/collect').status_code==409
            assert c.post('/api/admin/source/check',json={'url':'http://job.mohrss.gov.cn','authorized':True}).status_code==409
            assert c.post('/api/admin/faults',json={'enabled':True}).status_code==409
            overview=c.get('/api/admin/overview').json()
            assert len(overview['sources'])==1 and overview['sources'][0]['name']=='mohrss'
    finally:
        app.dependency_overrides.clear()
