def raw(**updates):
    return dict(job_id='A', title='开发', city='杭州市', salary='15K-25K·13薪',
                education='本科及以上', skills=['mysql','MYSQL','Python'],
                experience='1-3年', publish_date='2026-09-01', **updates)


def test_cleaning_and_salary():
    from backend.services.etl import clean_records
    rows, issues = clean_records([(1, raw())])
    row = rows[0]
    assert row['city'] == '杭州'
    assert (row['salary_min'],row['salary_max'],row['salary_months']) == (15000,25000,13)
    assert row['education'] == '本科'
    assert row['skills'] == ['MySQL', 'Python']
    assert row['salary_valid']
    assert any(i['field_name'] == 'city' for i in issues)


def test_missing_and_invalid_data():
    from backend.services.etl import clean_records
    a = raw(); a.pop('salary'); a.pop('education'); a.pop('skills')
    b = raw(); b['salary'] = '30K-10K'; b['publish_date'] = '2026-99-99'
    c = raw(); c.pop('title')
    d = raw(); d['salary'] = '500K-900K'
    for key, record in zip('ABCD', [a,b,c,d]):
        record['job_id'] = key
    rows, issues = clean_records([(1,a),(2,b),(3,c),(4,d)])
    assert len(rows) == 3
    assert rows[0]['education'] == '未知'
    assert rows[0]['skills'] == []
    assert rows[0]['salary_min'] is None
    assert not any(r['salary_valid'] for r in rows)
    assert rows[1]['publish_date'] is None
    assert {'missing', 'invalid_range', 'outlier', 'invalid_date'} <= {i['issue_type'] for i in issues}


def test_duplicate_first_wins():
    from backend.services.etl import clean_records
    a = raw(); b = raw(); b['title'] = '后来的重复'
    rows, issues = clean_records([(1,a),(2,b)])
    assert len(rows) == 1
    assert rows[0]['title'] == '开发'
    assert any(i['issue_type'] == 'duplicate' for i in issues)
