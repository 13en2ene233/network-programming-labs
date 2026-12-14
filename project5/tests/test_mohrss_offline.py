import json
from pathlib import Path
import pytest


def test_synthetic_sample_etl_has_no_invented_fields():
    from backend.services.mohrss import clean_records
    rows=[dict(acb200=i+1,aca112='示例岗位',aab004='示例公司',acb241=3500+i*10,
               aab302='杭州市',aac011='21' if i%2 else 'unknown') for i in range(60)]
    jobs,issues=clean_records(list(enumerate(rows,1)))
    assert len(jobs)==60 and len({j['source_job_id'] for j in jobs})==60
    for raw,job in zip(rows,jobs):
        assert job['source_job_id']==str(raw['acb200'])
        assert job['salary_raw']==raw['acb241']
        assert job['salary_min']==raw['acb241']
        assert all(job[k] is None for k in ('salary_max','salary_months','publish_date','experience_level','description'))
        assert job['skills']==[]
        assert job['region_raw']['aab302']==raw['aab302']
    assert any(i['issue_type']=='unknown_code' and i['field_name']=='education' for i in issues)


def test_lower_bound_unknown_and_duplicate():
    from backend.services.mohrss import clean_records
    raw={'acb200':123,'aca112':'测试岗位','acb241':'3000元以上','aac011':'not_known','acb239':'1','aab302':'未明确地区'}
    jobs,issues=clean_records([(1,raw),(2,raw)])
    assert len(jobs)==1 and jobs[0]['salary_min']==3000
    assert jobs[0]['salary_max'] is None and jobs[0]['education'] is None
    assert jobs[0]['job_type']=='全职'
    assert all(jobs[0][k] is None for k in ('province','city','district'))
    assert any(i['issue_type']=='duplicate' for i in issues)
    assert any(i['field_name']=='company' and i['issue_type']=='missing' for i in issues)


@pytest.mark.parametrize('value',[None,'面议','3000-5000',-1,0])
def test_invalid_lower_bound_not_used(value):
    from backend.services.mohrss import clean_records
    jobs,issues=clean_records([(1,{'acb200':1,'aca112':'岗位','acb241':value})])
    assert jobs[0]['salary_min'] is None and not jobs[0]['salary_valid']
    assert any(i['field_name']=='salary_min' for i in issues)


def test_filters_reject_obsolete_semantics():
    from backend.schemas.filters import JobFilters
    from pydantic import ValidationError
    for key in ('skill','experience','date_from','salary_max'):
        with pytest.raises(ValidationError): JobFilters(**{key:'1'})
    with pytest.raises(ValidationError): JobFilters(salary_min_from=5000,salary_min_to=3000)
    assert JobFilters(region='宝清县',job_type='全职').region=='宝清县'
