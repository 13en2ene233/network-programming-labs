from types import SimpleNamespace
from backend.services.job_merge import merge_candidate

def test_missing_and_empty_description_preserve_evidence():
    old = SimpleNamespace(title='岗位', company='公司', region_name='杭州', description='真实职责',
        description_source='list', description_status='complete', description_raw_record_id=1)
    for value in (None, ''):
        data, changed, _ = merge_candidate(dict(title='岗位',company='公司',region_name='杭州',
            description=value,description_source='list',description_status='missing',description_raw_record_id=None,raw_record_id=2), old)
        assert not changed and data['description']=='真实职责' and data['description_raw_record_id']==1

def test_same_description_not_downgraded_and_base_changes_detected():
    old = SimpleNamespace(title='旧岗位', company='旧公司', region_name='旧地区', description='职责',
        description_source='list', description_status='complete', description_raw_record_id=1)
    data, changed, _ = merge_candidate(dict(title='新岗位',company='新公司',region_name='新地区',
        description='职责',description_source='list',description_status='unverified',description_raw_record_id=2,raw_record_id=2), old)
    assert set(changed)=={'title','company','region_name'}
    assert data['description_status']=='complete' and data['description_raw_record_id']==1

def test_real_description_fills_null():
    old = SimpleNamespace(description=None,description_source=None,description_status=None)
    data,changed,_=merge_candidate(dict(description='真实职责',description_source='list',description_status='unverified',description_raw_record_id=2,raw_record_id=2),old)
    assert 'description' in changed and data['description_raw_record_id']==2

def test_verified_same_text_can_upgrade_evidence():
    old=SimpleNamespace(description='职责',description_source='list',description_status='unverified',description_raw_record_id=1)
    data,changed,_=merge_candidate(dict(description='职责',description_source='list',description_status='complete',description_raw_record_id=2),old)
    assert changed==['description_status'] and data['description_raw_record_id']==2
