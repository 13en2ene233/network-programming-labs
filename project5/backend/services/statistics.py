from sqlalchemy import select,func,case
from backend.models import Job
from backend.services.queries import conditions,sql_evidence,BUCKETS

def series(db,kind,filters):
    where=conditions(filters)
    if kind in ('regions','categories'):
        column=Job.region_name if kind=='regions' else Job.job_category
        stmt=select(column.label('name'),func.count().label('value')).where(*where,column.is_not(None)).group_by(column).order_by(func.count().desc(),column)
        if kind=='categories':
            stmt=stmt.limit(10)
    elif kind=='salary':
        bucket=case((Job.salary_min<3000,'<3000'),(Job.salary_min<5000,'3000-5000'),(Job.salary_min<8000,'5000-8000'),(Job.salary_min<12000,'8000-12000'),else_='12000+')
        stmt=select(bucket.label('name'),func.count().label('value')).where(*where,Job.salary_valid==True,Job.salary_min.is_not(None)).group_by(bucket)
    else:
        raise ValueError('当前阶段不支持该统计类型')
    rows=[dict(r) for r in db.execute(stmt).mappings()]
    items=rows
    if kind=='salary':
        counts={r['name']:r['value'] for r in rows}
        items=[{'name':name,'value':counts.get(name,0)} for name in BUCKETS]
    source_note=('BOSS 直聘学术测试样本；网站列表未提供结构化职业类别，相关图表可能为空。' if filters.source=='boss_zhipin_research' else '中国公共招聘网本地样本；地区保留原始层级。')
    return dict(items=items,evidence=sql_evidence(stmt,rows),filters=filters.model_dump(exclude_none=True),note=source_note+' 薪资按下限统计，不代表实际工资；区间左闭右开。')

def summary(db,filters):
    where=conditions(filters)
    stmt=select(func.count().label('total_jobs'),func.count(case((Job.salary_valid==True,Job.salary_min),else_=None)).label('valid_salary_jobs')).where(*where)
    result=dict(db.execute(stmt).mappings().one())
    ranked=select(Job.salary_min.label('value'),func.row_number().over(order_by=(Job.salary_min,Job.id)).label('rn'),func.count().over().label('n')).where(*where,Job.salary_valid==True,Job.salary_min.is_not(None)).subquery()
    median_stmt=select(func.avg(ranked.c.value)).where(ranked.c.rn.in_([func.floor((ranked.c.n+1)/2),func.floor((ranked.c.n+2)/2)]))
    median=db.scalar(median_stmt)
    result['median_salary_min']=float(median) if median is not None else None
    regions=series(db,'regions',filters)
    # Only the headline excludes the catch-all category; the chart retains all categories.
    category_stmt=select(Job.job_category.label('name'),func.count().label('value')).where(*where,Job.job_category.is_not(None),Job.job_category!='不便分类的其他从业人员').group_by(Job.job_category).order_by(func.count().desc(),Job.job_category).limit(1)
    categories=[dict(row) for row in db.execute(category_stmt).mappings()]
    return {**result,'top_region':regions['items'][0]['name'] if regions['items'] else None,'top_category':categories[0]['name'] if categories else None,'evidence':[sql_evidence(stmt,[result]),sql_evidence(median_stmt,[{'median_salary_min':result['median_salary_min']}]),regions['evidence'],sql_evidence(category_stmt,categories)]}
