from backend.services.descriptions import clean_description,plain,compare_descriptions,detail_description

def test_entities_tags_and_scripts():
    result=clean_description('<p>Python &amp; SQL</p><script>alert(1)</script><p>9:00-18:00，工资3000-5000元，2年以上</p>')
    assert result['text']=='Python & SQL\n9:00-18:00，工资3000-5000元，2年以上'

def test_contact_removal_preserves_requirements():
    result=clean_description('职责：开发Python；联系人：张三；手机：13812345678；邮箱：test@example.com\n要求2年以上，9:00上班，工资5000元')
    assert all(x not in result['text'] for x in ('张三','13812345678','test@example.com'))
    assert '2年以上' in result['text'] and '9:00' in result['text'] and '5000元' in result['text']

def test_completeness_and_missing():
    assert compare_descriptions('<p>开发 &amp; 测试</p>','开发 & 测试')=='complete'
    assert compare_descriptions('负责教学……','负责教学和课程设计')=='partial'
    assert compare_descriptions(None,'真实描述')=='missing'
    assert compare_descriptions('列表文本',None)=='unverified'
    assert clean_description(None)['text'] is None

def test_detail_label_extraction():
    text,meta=detail_description('<li>岗位描述：<span>负责教学</span></li><li>联系电话：123</li>')
    assert plain(text)=='负责教学' and meta['confirmed']

def test_adapter_sanitizes_description_before_raw_storage():
    from backend.services.mohrss_adapter import parse
    import html,json
    value={'acb200':1,'aca112':'教师','acb22a':'<p>负责教学，2年经验</p>联系人：李四；电话：13812345678','aae004':'李四'}
    rows,_=parse('<input id="findjoblist" value="'+html.escape(json.dumps([value]))+'">')
    assert 'aae004' not in rows[0]
    assert '李四' not in rows[0]['acb22a'] and '13812345678' not in rows[0]['acb22a']
    assert rows[0]['_description']['status']=='unverified'
    from backend.services.mohrss import clean_records
    jobs,issues=clean_records([(9,rows[0])])
    assert jobs[0]['description_raw_record_id']==9
    assert jobs[0]['description_status']=='unverified'
    assert not any(i['field_name']=='description' for i in issues)

def test_supplement_existing_job_only_and_idempotent():
    from types import SimpleNamespace
    from backend.services.description_importer import apply_description
    job=SimpleNamespace(id=7,title='原岗位',salary_min=3000,raw_record_id=2,description=None,
                        description_source=None,description_status=None,description_raw_record_id=None)
    raw=SimpleNamespace(id=99,raw_json={'acb22a':'负责教学','_description':{'status':'complete'}})
    assert apply_description(job,raw)
    assert not apply_description(job,raw)
    assert job.id==7 and job.title=='原岗位' and job.salary_min==3000 and job.raw_record_id==2
    assert job.description=='负责教学' and job.description_raw_record_id==99
    assert not apply_description(job,SimpleNamespace(id=100,raw_json={'acb22a':None}))
    assert job.description=='负责教学'
    text,meta=detail_description('<div><span><span>岗位描述</span></span><div>负责教学</div></div>')
    assert plain(text)=='负责教学' and meta['confirmed']
