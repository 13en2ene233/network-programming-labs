import html,json
import httpx
from backend.services.mohrss_fetch import fetch_page

def content(page=5000):
    fields={'findjoblist':json.dumps([{'acb200':99,'aca112':'岗位','acb22a':'工资3000元；电话：1234567890'}]),'pageNo':str(page),'totalpages':'12000','totalcount':'240000'}
    return ''.join('<input id="'+k+'" value="'+html.escape(v)+'">' for k,v in fields.items())

def test_page_metadata_and_safe_description():
    rows,result=fetch_page(5000,httpx.MockTransport(lambda r:httpx.Response(200,text=content())))
    assert result['failure_reason'] is None and result['metadata']['pageNo']=='5000'
    assert '1234567890' not in rows[0]['acb22a'] and '3000元' in rows[0]['acb22a']

def test_rollback_and_restriction_and_no_retry():
    for status,body,expected in [(200,content(1),'pagination_metadata_mismatch'),(429,'','access_restriction_stop'),(403,'','access_restriction_stop')]:
        calls=[]
        def handler(r):calls.append(r);return httpx.Response(status,text=body)
        _,result=fetch_page(5000,httpx.MockTransport(handler))
        assert result['failure_reason']==expected and len(calls)==1
