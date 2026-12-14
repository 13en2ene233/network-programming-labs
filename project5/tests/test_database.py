def test_required_tables_and_unique_keys():
    from backend.models import Base
    assert {'sources','collection_runs','raw_requests','raw_records','jobs','skills',
            'job_skills','data_quality_issues','import_runs'} <= set(Base.metadata.tables)
    from sqlalchemy import UniqueConstraint
    keys = [tuple(c.name for c in x.columns) for x in Base.metadata.tables['jobs'].constraints
            if isinstance(x, UniqueConstraint)]
    assert ('source_id', 'source_job_id') in keys
