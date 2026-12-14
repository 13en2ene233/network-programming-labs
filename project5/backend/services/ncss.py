"""国家大学生就业服务平台列表适配；原始响应由证据层原样保存。"""
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
import hashlib
import math
ENDPOINT='https://www.ncss.cn/student/jobs/jobslist/ajax/'
PAGE_URL='https://www.ncss.cn/student/jobs/index.html'

def is_ncss(endpoint):
    return endpoint==ENDPOINT

def source_job_id(row):
    value=row.get('jobId')
    return 'ncss_'+hashlib.sha256(value.encode()).hexdigest() if isinstance(value,str) and value else None

def original_url(row):
    value=row.get('jobId')
    return 'https://www.ncss.cn/student/jobs/'+quote(value,safe='')+'/detail.html' if isinstance(value,str) and value else None

def validate(data,page,page_size,expected_total=None):
    if not isinstance(data,dict) or data.get('flag') is not True or not isinstance(data.get('data'),dict):
        raise ValueError('NCSS 未返回成功的岗位响应')
    body=data['data'];meta=body.get('pagenation');rows=body.get('list')
    if not isinstance(meta,dict) or meta.get('offset')!=page or meta.get('limit')!=page_size:
        raise ValueError('NCSS 分页元数据不匹配')
    count,pages=meta.get('count'),meta.get('total')
    if type(count) is not int or not 0<=count<=1000000 or type(pages) is not int or pages!=math.ceil(count/page_size):
        raise ValueError('NCSS 总量与总页数不匹配')
    if expected_total is not None and count!=expected_total:
        raise ValueError('NCSS 可用记录数在采集期间变化')
    expected=max(0,min(page_size,count-(page-1)*page_size))
    if not isinstance(rows,list) or len(rows)!=expected or not all(isinstance(r,dict) and isinstance(r.get('jobId'),str) and r['jobId'] for r in rows):
        raise ValueError('NCSS 岗位列表无效')
    return {'page':page,'page_size':page_size,'total':count,'data':rows,'has_next':page<pages,'total_pages':max(1,pages)}

def map_record(row):
    try:
        published=datetime.fromtimestamp(int(row['publishDate'])/1000,ZoneInfo('Asia/Shanghai')).date().isoformat()
    except (KeyError,TypeError,ValueError,OverflowError,OSError):published=None
    low,high=row.get('lowMonthPay'),row.get('highMonthPay')
    salary=None
    if low is not None or high is not None:
        try:
            a,b=Decimal(str(low)),Decimal(str(high))
            if not a.is_finite() or not b.is_finite():raise ValueError()
            if a!=0 or b!=0:salary=f'{a:f}K-{b:f}K'
        except (InvalidOperation,ValueError):salary='invalid_ncss_salary'
    return dict(job_id=source_job_id(row),title=row.get('jobName'),company=row.get('recName'),
        city=row.get('areaCodeName'),education=(row.get('degreeName') or '').replace('专科','大专') or None,
        salary=salary,publish_date=published,experience=None,skills=None,description=None,source='ncss')
