"""pandas 完成批次字段标准化，返回正式候选与可审计质量事件。"""
from datetime import date
import re
import pandas as pd
from scripts.generate_dataset import SKILLS

SKILL_MAP = {name.casefold(): name for name in SKILLS}
EXPERIENCE = {'不限','应届','1年以内','1-3年','3-5年','5年以上'}


def salary(value):
    if value is None or str(value).strip() == '':
        return None, None, None, False, 'missing'
    match = re.fullmatch(r'\s*(\d+(?:\.\d+)?)K\s*-\s*(\d+(?:\.\d+)?)K(?:·(\d+)薪)?\s*', str(value), re.I)
    if not match:
        return None, None, None, False, 'invalid_format'
    low, high = int(float(match[1])*1000), int(float(match[2])*1000)
    months = int(match[3] or 12)
    reason = ('invalid_range' if low > high else
              'outlier' if low <= 0 or high > 100000 or not 1 <= months <= 24 else None)
    return low, high, months, reason is None, reason


def clean_records(records):
    if not records:
        return [], []
    originals = {rid: data for rid, data in records}
    frame = pd.DataFrame([{'_raw_id': rid, **data} for rid, data in records])
    for column in ['job_id','title','city','education','experience','publish_date']:
        if column not in frame:
            frame[column] = None
    # nullable string dtype 避免把 NaN 变成字符串 'nan'。
    frame['job_id'] = frame['job_id'].astype('string').str.strip()
    frame['title'] = frame['title'].astype('string').str.strip()
    frame['city_clean'] = frame['city'].astype('string').str.strip().str.removesuffix('市').fillna('未知')
    frame['education_clean'] = frame['education'].astype('string').str.strip().str.replace('及以上','',regex=False).fillna('未知').replace('', '未知')
    frame['date_clean'] = pd.to_datetime(frame['publish_date'], format='%Y-%m-%d', errors='coerce')
    duplicate = frame['job_id'].notna() & frame['job_id'].duplicated(keep='first')
    cleaned, issues = [], []
    for idx, row in frame.iterrows():
        rid = int(row['_raw_id'])
        original = originals[rid]
        def issue(field, kind, action, value=None, severity='warning'):
            issues.append(dict(raw_record_id=rid, field_name=field, issue_type=kind,
                original_value=original.get(field), cleaned_value=value, action=action, severity=severity))
        if duplicate.loc[idx]:
            issue('job_id','duplicate','skip_duplicate')
            continue
        if pd.isna(row['job_id']) or not row['job_id'] or len(row['job_id']) > 100:
            issue('job_id','missing' if pd.isna(row['job_id']) or not row['job_id'] else 'invalid_length','reject',severity='error')
            continue
        if pd.isna(row['title']) or not row['title'] or len(row['title']) > 200:
            issue('title','missing' if pd.isna(row['title']) or not row['title'] else 'invalid_length','reject',severity='error')
            continue
        low, high, months, valid, reason = salary(original.get('salary'))
        if reason:
            issue('salary',reason,'keep_null' if reason == 'missing' else 'excluded_from_salary_analysis')
        else:
            issue('salary','normalized','parse_monthly_salary',{'min':low,'max':high,'months':months},'info')
        skill_values = original.get('skills')
        if not isinstance(skill_values, list):
            issue('skills','missing' if skill_values is None else 'invalid_type','keep_empty',[])
            skill_values = []
        skills = sorted({SKILL_MAP.get(str(s).strip().casefold(), str(s).strip()) for s in skill_values
                         if isinstance(s,str) and 0 < len(s.strip()) <= 100})
        if skill_values and skills != skill_values:
            issue('skills','normalized','canonicalize_and_deduplicate',skills,'info')
        for field, value in [('city',row['city_clean']),('education',row['education_clean'])]:
            if original.get(field) != value:
                issue(field,'missing' if not original.get(field) else 'normalized','standardize',value,
                      'warning' if not original.get(field) else 'info')
        published = row['date_clean'].date() if pd.notna(row['date_clean']) else None
        if published is None:
            issue('publish_date','invalid_date' if original.get('publish_date') else 'missing','keep_null')
        experience = str(original.get('experience') or '').strip()
        if experience not in EXPERIENCE:
            issue('experience','missing' if not experience else 'unknown_value','set_unknown','未知')
            experience = '未知'
        cleaned.append(dict(raw_record_id=rid, source_job_id=str(row['job_id']), title=str(row['title']),
            job_category=str(original.get('job_category') or '其他')[:100],
            company=str(original.get('company') or '未知')[:200], city=row['city_clean'][:50],
            district=str(original.get('district') or '')[:100], salary_min=low, salary_max=high,
            salary_months=months, salary_valid=valid, education=row['education_clean'][:50],
            experience_level=experience, description=str(original.get('description') or ''),
            publish_date=published, skills=skills))
    return cleaned, issues
