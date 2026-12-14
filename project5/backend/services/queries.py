from sqlalchemy import select,func,or_
from backend.database import engine
from backend.models import Job,Source
from backend.services.trace import row_dict
from backend.services.mohrss import SOURCE_NAME

BUCKETS={'<3000':(0,3000),'3000-5000':(3000,5000),'5000-8000':(5000,8000),'8000-12000':(8000,12000),'12000+':(12000,None)}
PUBLIC_SOURCES=('mohrss','boss_zhipin_research')

def active_source_ids():
    return select(Source.id).where(Source.name==SOURCE_NAME)

def active_job():
    return Job.source_id.in_(active_source_ids())

def public_job():
    return Job.source_id.in_(select(Source.id).where(Source.name.in_(PUBLIC_SOURCES)))

def source_job(source):
    if source not in PUBLIC_SOURCES:
        raise ValueError('未知数据来源')
    return Job.source_id.in_(select(Source.id).where(Source.name==source))

def conditions(filters,source_override=None):
    where=[public_job() if source_override=='all_public' else source_job(filters.source)]
    if filters.title and filters.title.strip():
        where.append(Job.title.contains(filters.title.strip(),autoescape=True))
    if filters.keyword and filters.keyword.strip():
        word=filters.keyword.strip()
        where.append(or_(Job.title.contains(word,autoescape=True),Job.company.contains(word,autoescape=True)))
    for name,column in [('region',Job.region_name),('education',Job.education),('job_type',Job.job_type),('job_category',Job.job_category)]:
        if getattr(filters,name):
            where.append(column==getattr(filters,name))
    if filters.salary_min_from is not None:
        where.extend([Job.salary_valid==True,Job.salary_min>=filters.salary_min_from])
    if filters.salary_min_to is not None:
        where.extend([Job.salary_valid==True,Job.salary_min<=filters.salary_min_to])
    if filters.salary_bucket:
        low,high=BUCKETS[filters.salary_bucket]
        where.extend([Job.salary_valid==True,Job.salary_min>=low])
        if high is not None:
            where.append(Job.salary_min<high)
    return where

def sql_evidence(statement,rows):
    compiled=statement.compile(engine,compile_kwargs={'render_postcompile':True})
    return dict(sql=str(compiled),parameters=compiled.params,results=rows)

def jobs_page(db,filters,extra_where=(),source_override=None):
    where=conditions(filters,source_override)+list(extra_where)
    total=db.scalar(select(func.count()).select_from(Job).where(*where))
    stmt=select(Job).where(*where).order_by(Job.id).offset((filters.page-1)*filters.page_size).limit(filters.page_size)
    items=[row_dict(j) for j in db.scalars(stmt)]
    return dict(total=total,page=filters.page,page_size=filters.page_size,items=items,evidence=sql_evidence(stmt,[{'id':i['id']} for i in items]))
