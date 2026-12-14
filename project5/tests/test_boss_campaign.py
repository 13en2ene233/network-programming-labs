from types import SimpleNamespace
import pytest
from backend.services import boss_campaign as campaign


def setup(monkeypatch,tmp_path,counts,failed=False):
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'campaign.json')
    monkeypatch.setattr(campaign,'PAUSE_PATH',tmp_path/'campaign.pause')
    monkeypatch.setattr(campaign,'plan',lambda:[dict(keyword=str(i),city='杭州',max_pages=20) for i in range(8)])
    monkeypatch.setattr(campaign,'unique_jobs',lambda:counts[0])
    class DB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def scalars(self,*args):return [SimpleNamespace(status='partial_failed' if failed else 'completed',error='access_restriction_stop')]
    monkeypatch.setattr(campaign,'Session',DB)


def test_target_stops_and_checkpoint_is_durable(monkeypatch,tmp_path):
    counts=[49990];setup(monkeypatch,tmp_path,counts)
    calls=[]
    def collect(group,*args,**kwargs):
        calls.append(kwargs);counts[0]=50005;return 'batch'
    monkeypatch.setattr(campaign,'collect_batch',collect)
    campaign.run_campaign()
    state=campaign.read_state()
    assert state['status']=='completed' and state['next_search']==4
    assert state['final_jobs']==50005 and len(calls)==1
    assert calls[0]['target_jobs']==50000


def test_restriction_stops_without_next_batch_or_resume(monkeypatch,tmp_path):
    import pytest
    setup(monkeypatch,tmp_path,[100],failed=True)
    calls=[]
    monkeypatch.setattr(campaign,'collect_batch',lambda *a,**k:calls.append(a) or 'batch')
    campaign.run_campaign()
    assert len(calls)==1
    assert campaign.read_state()['reason']=='access_restriction_stop'
    with pytest.raises(ValueError):campaign.validate_start()
    with pytest.raises(ValueError):campaign.validate_start(True)


def test_pause_resume_skips_completed_searches(monkeypatch,tmp_path):
    counts=[100];setup(monkeypatch,tmp_path,counts)
    calls=[]
    def collect(group,*a,**k):
        calls.append([s['keyword'] for s in group])
        counts[0]+=1;campaign.request_pause();return 'batch'
    monkeypatch.setattr(campaign,'collect_batch',collect)
    campaign.run_campaign();assert campaign.read_state()['status']=='paused'
    campaign.run_campaign(True)
    assert calls==[['0','1','2','3'],['4','5','6','7']]


def test_manual_recovery_rejects_access_restrictions(monkeypatch,tmp_path):
    import pytest
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'campaign.json')
    campaign.save({'id':'c','status':'stopped','last_batch_id':'b'})
    rows=[SimpleNamespace(status='partial_failed',error='list_response_not_captured',config={'campaign_id':'c'})]
    class DB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def scalars(self,*args):return rows
    monkeypatch.setattr(campaign,'Session',DB)
    campaign.validate_recovery()
    for reason in ('access_restriction_stop','login_required','pagination_metadata_mismatch','resume_page_changed'):
        rows[0].error=reason
        with pytest.raises(ValueError):campaign.validate_recovery()


def test_explicit_reauth_keeps_automatic_and_access_restriction_guards(monkeypatch,tmp_path):
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'campaign.json')
    state={'id':'c','status':'stopped','reason':'login_or_access_restriction_stop','last_batch_id':'b'}
    campaign.save(state)
    rows=[SimpleNamespace(status='partial_failed',error=state['reason'],config={'campaign_id':'c'})]
    class DB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def scalars(self,*args):return rows
    monkeypatch.setattr(campaign,'Session',DB)
    with pytest.raises(ValueError):campaign.validate_recovery()
    campaign.validate_recovery(manual_reauth=True)
    rows.append(SimpleNamespace(status='partial_failed',error='access_restriction_stop',config={'campaign_id':'c'}))
    with pytest.raises(ValueError):campaign.validate_recovery(manual_reauth=True)
    rows.pop()
    state['recovery_history']=[{'batch_id':'b','manual_reauth':True}]
    campaign.save(state)
    with pytest.raises(ValueError):campaign.validate_recovery(manual_reauth=True)


def test_visibility_recovery_does_not_allow_mixed_access_restrictions(monkeypatch,tmp_path):
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'campaign.json')
    campaign.save({'id':'c','status':'stopped','reason':'browser_not_visible','last_batch_id':'b'})
    rows=[SimpleNamespace(status='partial_failed',error='browser_not_visible',config={'campaign_id':'c'}),
          SimpleNamespace(status='completed',error=None,config={'campaign_id':'c'})]
    class DB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def scalars(self,*args):return rows
    monkeypatch.setattr(campaign,'Session',DB)
    campaign.validate_recovery()
    rows[1].status='partial_failed';rows[1].error='login_required'
    with pytest.raises(ValueError):campaign.validate_recovery()


@pytest.mark.parametrize('stop_reason',['resume_page_changed','request_page_unconfirmed'])
def test_changed_group_continuation_preserves_history_and_rejects_restrictions(monkeypatch,tmp_path,stop_reason):
    import pytest
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'state.json')
    group=[{'keyword':'销售','city':'杭州','max_pages':20}]
    monkeypatch.setattr(campaign,'plan',lambda:group)
    state={'id':'c','status':'stopped','reason':stop_reason,'last_batch_id':'b',
           'next_search':0,'current_searches':group}
    campaign.save(state)
    restriction=[None]
    rows=[SimpleNamespace(status='partial_failed',error=stop_reason,config={'campaign_id':'c'})]
    class DB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def scalars(self,*args):return rows
        def scalar(self,*args):return restriction[0]
    monkeypatch.setattr(campaign,'Session',DB)
    restriction[0]=123
    with pytest.raises(ValueError):campaign.validate_changed_group()
    restriction[0]=None
    rows[0].error='login_required'
    with pytest.raises(ValueError):campaign.validate_changed_group()
    rows[0].error=stop_reason
    calls=[]
    monkeypatch.setattr(campaign,'run_campaign',lambda resume:calls.append(resume))
    campaign.continue_after_changed_group()
    after=campaign.read_state()
    assert calls==[True] and after['next_search']==1 and after['status']=='paused'
    assert after['abandoned_groups'][0]['batch_id']=='b'
    assert after['abandoned_groups'][0]['reason']==stop_reason


def test_cross_process_pause_marker_stops_before_next_search(monkeypatch,tmp_path):
    setup(monkeypatch,tmp_path,[100])
    calls=[]
    def collect(*args,**kwargs):
        calls.append(args)
        campaign.PAUSE_PATH.write_text('external pause',encoding='utf-8')
        return 'batch'
    monkeypatch.setattr(campaign,'collect_batch',collect)
    campaign.run_campaign()
    assert len(calls)==1 and campaign.read_state()['status']=='paused'


def test_changed_group_can_contain_completed_search(monkeypatch,tmp_path):
    monkeypatch.setattr(campaign,'STATE_PATH',tmp_path/'state.json')
    group=[{'keyword':'销售','city':city,'max_pages':20} for city in ('杭州','澳门')]
    monkeypatch.setattr(campaign,'plan',lambda:group)
    campaign.save({'id':'c','status':'stopped','reason':'resume_page_changed','last_batch_id':'b',
        'next_search':0,'current_searches':group})
    rows=[SimpleNamespace(status='partial_failed',error='resume_page_changed',config={'campaign_id':'c'}),
          SimpleNamespace(status='completed',error=None,config={'campaign_id':'c'})]
    class DB:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def scalars(self,*args):return rows
        def scalar(self,*args):return None
    monkeypatch.setattr(campaign,'Session',DB)
    monkeypatch.setattr(campaign,'run_campaign',lambda resume:None)
    campaign.continue_after_changed_group()
    state=campaign.read_state()
    assert state['next_search']==2
    assert state['abandoned_groups'][0]['search_count']==1
    assert state['abandoned_groups'][0]['group_size']==2
    assert rows[1].status=='completed'
