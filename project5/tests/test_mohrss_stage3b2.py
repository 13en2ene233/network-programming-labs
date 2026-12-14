import json
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import pytest
from backend.services.job_merge import merge_candidate
from backend.services import mohrss_live_scope

def test_verified_different_description_not_downgraded():
    prior=SimpleNamespace(description='已核对完整描述',description_source='list',description_status='complete',description_raw_record_id=1)
    data,changed,_=merge_candidate(dict(description='新的未核验内容',description_source='list',description_status='unverified',description_raw_record_id=2),prior)
    assert not changed and data['description_raw_record_id']==1

def test_truncated_prefix_preserves_longer_description():
    prior=SimpleNamespace(description='负责软件开发和测试',description_source='list',description_status='unverified',description_raw_record_id=1)
    data,changed,_=merge_candidate(dict(description='负责软件开发…',description_source='list',description_status='unverified',description_raw_record_id=2),prior)
    assert not changed and data['description']=='负责软件开发和测试'

def test_permit_is_run_bound_stage_bound_and_revocable(tmp_path,monkeypatch):
    path=tmp_path/'permit.json';monkeypatch.setattr(mohrss_live_scope,'PERMIT_PATH',path)
    permit={'active':True,'run_id':'authorized','max_pages':500,'detail_http_cap':6,'stage_ceiling':20,
        'expires_at':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}
    path.write_text(json.dumps(permit),encoding='utf-8')
    assert mohrss_live_scope.check_scope('authorized',20)
    for rid,page in [('other',1),('authorized',21),('authorized',501)]:
        with pytest.raises(ValueError): mohrss_live_scope.check_scope(rid,page)
    permit['active']=False;path.write_text(json.dumps(permit),encoding='utf-8')
    with pytest.raises(ValueError): mohrss_live_scope.check_scope('authorized',1)

def test_description_coverage_requires_processed_fields_and_review_of_large_drop():
    from backend.services.coverage import coverage_gate
    baseline={'raw_records':400,'cleaning_processed':400,'acb22a_present':400,'safe_nonempty':400,'acb22a_input_nonempty':400}
    assert coverage_gate(baseline)
    assert not coverage_gate({**baseline,'cleaning_processed':399})
    assert not coverage_gate({**baseline,'safe_nonempty':0})
    assert not coverage_gate({**baseline,'safe_nonempty':300},baseline)
