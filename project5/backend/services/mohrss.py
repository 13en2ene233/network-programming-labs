"""Offline MOHRSS pandas ETL. Unknown values stay NULL."""
import re
import pandas as pd
from backend.services.descriptions import clean_description

SOURCE_NAME = 'mohrss'
EDUCATION = {'11':'博士研究生','14':'硕士研究生','21':'大学本科','31':'大学专科',
             '41':'中等专科','44':'职业高中','47':'技工学校','61':'普通高中',
             '71':'初中','81':'小学','90':'其他'}
JOB_TYPES = {'1':'全职','2':'兼职','3':'实习','4':'临时','5':'小时工','6':'均可'}


def clean_records(records):
    if not records:
        return [], []
    frame = pd.DataFrame([{'_rid':rid, **row} for rid,row in records])
    for col in ('acb200','aca112','aac011','acb239'):
        if col not in frame:
            frame[col] = None
        frame[col] = frame[col].astype('string').str.strip()
    frame['education_clean'] = frame['aac011'].map(EDUCATION)
    frame['job_type_clean'] = frame['acb239'].map(JOB_TYPES)
    original = dict(records)
    seen, cleaned, issues = set(), [], []
    for _,row in frame.iterrows():
        rid = int(row['_rid']); raw = original[rid]
        def issue(field, kind='missing', action='keep_null', value=None):
            issues.append(dict(raw_record_id=rid,field_name=field,issue_type=kind,
                original_value=value,cleaned_value=None,action=action,severity='warning'))
        def val(x):
            return None if x is None or pd.isna(x) or str(x).strip()=='' else str(x).strip()
        # Preserve integer source IDs when another row has a missing ID:
        # pandas otherwise promotes the entire numeric column to float.
        jid, title = val(raw.get('acb200')), val(row['aca112'])
        if not jid or len(jid)>100 or not title or len(title)>200:
            issue('source_job_id' if not jid or len(jid)>100 else 'title','missing_or_invalid','reject')
            continue
        if jid in seen:
            issue('source_job_id','duplicate','skip_duplicate',jid)
            continue
        seen.add(jid)
        salary_raw = raw.get('acb241')
        match = re.fullmatch(r'(\d+)(?:元以上)?',str(salary_raw).strip())
        low = int(match[1]) if match else None
        if low is None or not 0<low<=100000:
            issue('salary_min','missing' if salary_raw in (None,'') else 'invalid_format',value=salary_raw)
            low = None
        region = {k:raw.get(k) for k in ('aab301','aab302','area','area_')}
        region_name = val(raw.get('aab302')) or val(raw.get('area_'))
        region_code = val(raw.get('aab301'))
        province=city=district=None
        for label in (val(raw.get('aab302')),val(raw.get('area_'))):
            if label and label.endswith(('省','自治区')):
                province = label
        if region_code and re.fullmatch(r'\d{6}',region_code) and region_name:
            if region_name.endswith('市') and region_code.endswith('00') and not region_code.endswith('0000'):
                city = region_name
            elif region_name.endswith(('区','县')) and not region_code.endswith('00'):
                district = region_name
        for field,value in [('province',province),('city',city),('district',district)]:
            if value is None:
                issue(field,'unresolved_region',value=region)
        for field in ('aab301','aab302','area','area_'):
            if raw.get(field) in (None,''):
                issue(field)
        edu_code,type_code=val(row['aac011']),val(row['acb239'])
        edu,job_type=val(row['education_clean']),val(row['job_type_clean'])
        if edu is None:
            issue('education','unknown_code' if edu_code else 'missing',value=raw.get('aac011'))
        if job_type is None:
            issue('job_type','unknown_code' if type_code else 'missing',value=raw.get('acb239'))
        company,category,category_code = (val(raw.get(k)) for k in ('aab004','aca111_','aca111'))
        for field,value in [('company',company),('job_category',category),('job_category_code',category_code)]:
            if value is None:
                issue(field)
        for field in ('salary_max','salary_months','publish_date','skills','experience_level'):
            issue(field,'unconfirmed','keep_null' if field!='skills' else 'keep_empty')
        description=None;description_source=None;description_status=None
        if raw.get('_privacy_withheld'):
            description_source='list';description_status='pending_review'
            issue('description','privacy_pending_review','withhold_description_keep_safe_fields')
        elif 'acb22a' in raw:
            description=clean_description(raw.get('acb22a'))['text']
            description_source='list'
            claimed=(raw.get('_description') or {}).get('status')
            description_status=('missing' if not description else claimed if claimed in ('complete','partial','unverified') else 'unverified')
            if not description: issue('description','missing')
        else:
            issue('description','missing_from_snapshot')
        cleaned.append(dict(source_job_id=jid,title=title,company=company,
            region_code=region_code,region_raw=region,region_name=region_name,province=province,city=city,district=district,
            salary_raw=salary_raw,salary_min=low,salary_max=None,salary_months=None,salary_valid=low is not None,
            education_raw=edu_code,education=edu,job_type_raw=type_code,job_type=job_type,
            job_category_code=category_code,job_category=category,description=description,publish_date=None,
            description_source=description_source,description_status=description_status,
            description_raw_record_id=rid if description is not None else None,
            experience_level=None,skills=[],raw_record_id=rid))
    return cleaned, issues
