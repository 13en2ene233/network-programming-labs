"""MOHRSS list-only parser. Never retain contacts or unrestricted HTML."""
import hashlib
import json
import re
from backend.services.descriptions import clean_description
from html.parser import HTMLParser

ENDPOINT = 'http://job.mohrss.gov.cn/cjobs/jobinfolist/listJobinfolist'
SAFE = {'acb200','aca112','aab004','aab301','aab302','area','area_',
        'acb241','aac011','acb239','s_uptime','s_ctime','s_acb207',
        'aca111','aca111_','s_aae397','s_aae398'}

class Inputs(HTMLParser):
    def __init__(self):
        super().__init__(); self.values = {}
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'input': self.values[a.get('id', a.get('name',''))] = a.get('value','')

def restricted(status, body):
    return status in (401,403,429) or bool(re.search(
        r'访问过于频繁|访问受限|禁止访问|请完成.{0,10}验证|请输入验证码|人机验证|Access Denied|Too Many Requests|captcha', body, re.I))

def job_id(row):
    value = row.get('acb200')
    return '' if value is None else str(value).strip()

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def parse(body):
    parser = Inputs(); parser.feed(body)
    try:
        rows = json.loads(parser.values['findjoblist'])
    except (KeyError,ValueError) as exc:
        raise ValueError('parse_failure') from exc
    if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):
        raise ValueError('parse_failure')
    safe = []
    for row in rows:
        item = {}
        for key,value in row.items():
            if key == 'acb22a':
                cleaned = clean_description(value)
                item['acb22a'] = cleaned['text']
                item['_description'] = {**{k:v for k,v in cleaned.items() if k!='text'},'input_nonempty':isinstance(value,str) and bool(value.strip()),
                    'source':'list','status':'unverified' if cleaned['text'] else 'missing'}
                continue
            if key not in SAFE: continue
            if isinstance(value,(list,dict)): raise ValueError('unexpected_field_type')
            if isinstance(value,str):
                value = re.sub(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}', '[REDACTED_EMAIL]',value)
                value = re.sub(r'(?<!\d)1[3-9]\d{9}(?!\d)', '[REDACTED_PHONE]',value)
            item[key] = value
        safe.append(item)
    return safe, {k:v for k,v in parser.values.items() if k in ('pageNo','pagecount','totalpages','totalcount','pageSize')}

def inspect_page(rows, history):
    """history contains accepted pages only. Full ID-set replay is fatal."""
    ids = [job_id(r) for r in rows]; present = [x for x in ids if x]
    previous = {job_id(r) for page in history for r in page if job_id(r)}
    metrics = dict(within_page_duplicate_ids=len(present)-len(set(present)),
                   cross_page_duplicate_ids=sum(x in previous for x in present),
                   empty_ids=ids.count(''), empty_titles=sum(not str(r.get('aca112') or '').strip() for r in rows),
                   empty_companies=sum(not str(r.get('aab004') or '').strip() for r in rows))
    reason = None
    if not rows: reason = 'empty_page'
    elif len(rows)>20: reason = 'page_size_exceeded'
    elif any(digest(rows)==digest(p) or (present and set(present)=={job_id(r) for r in p if job_id(r)}) for p in history):
        reason = 'repeated_page_stop'
    return metrics, reason
