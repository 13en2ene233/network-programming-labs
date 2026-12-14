"""Additive migration: preserve all legacy jobs, accounts and evidence."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sqlalchemy import inspect,text
from backend.database import engine
from backend.models import Base

ADDITIONS={
    'jobs': {'region_code':'VARCHAR(50)','region_raw':'JSON','region_name':'VARCHAR(100)',
             'province':'VARCHAR(50)','salary_raw':'JSON','education_raw':'VARCHAR(50)',
             'job_type_raw':'VARCHAR(50)','job_type':'VARCHAR(50)','job_category_code':'VARCHAR(50)'},
    'raw_requests':{'evidence_kind':'VARCHAR(50)','artifact_hash':'VARCHAR(64)'}}

def migrate():
    Base.metadata.create_all(engine)
    added=[]
    for table,columns in ADDITIONS.items():
        existing={col['name'] for col in inspect(engine).get_columns(table)}
        for name,ddl in columns.items():
            if name not in existing:
                with engine.begin() as db:
                    db.execute(text(f'ALTER TABLE `{table}` ADD COLUMN `{name}` {ddl} NULL'))
                added.append(f'{table}.{name}')
    return added

if __name__=='__main__':
    print({'added_columns':migrate()})
