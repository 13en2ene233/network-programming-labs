"""规范化数据模型。JSON 仅用于原始证据、配置与实验结果。"""
from datetime import datetime, timezone
from sqlalchemy import (Column, Integer, BigInteger, String, Text, Date, DateTime, Float,
                        Boolean, JSON, ForeignKey, UniqueConstraint)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Source(Base):
    __tablename__ = 'sources'
    id = Column(Integer, primary_key=True)
    name = Column(String(100), nullable=False, unique=True)
    base_url = Column(String(500), nullable=False)
    description = Column(Text)


class CollectionRun(Base):
    __tablename__ = 'collection_runs'
    id = Column(String(64), primary_key=True)
    source_id = Column(Integer, ForeignKey('sources.id'), nullable=False)
    started_at = Column(DateTime, default=now)
    ended_at = Column(DateTime)
    status = Column(String(30), default='pending', nullable=False)
    total_pages = Column(Integer)
    success_pages = Column(Integer, default=0)
    failed_pages = Column(Integer, default=0)
    processed_pages = Column(Integer, default=0)
    raw_record_count = Column(Integer, default=0)
    config = Column(JSON, nullable=False)
    error = Column(Text)


class RawRequest(Base):
    __tablename__ = 'raw_requests'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    collection_run_id = Column(String(64), ForeignKey('collection_runs.id'), nullable=False, index=True)
    page = Column(Integer, nullable=False)
    request_url = Column(Text, nullable=False)
    collected_at = Column(DateTime, nullable=False)
    http_status = Column(Integer)
    elapsed_ms = Column(Float, nullable=False)
    response_size = Column(Integer, nullable=False)
    record_count = Column(Integer, nullable=False)
    response_hash = Column(String(64))
    raw_file_path = Column(Text)
    success = Column(Boolean, nullable=False)
    failure_reason = Column(String(100))
    retry_count = Column(Integer, nullable=False)
    retry_exhausted = Column(Boolean, default=False)
    evidence_kind = Column(String(50), default="original_response")
    artifact_hash = Column(String(64))
    __table_args__ = (UniqueConstraint('collection_run_id', 'page', 'retry_count'),)


class RawRecord(Base):
    __tablename__ = 'raw_records'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    raw_request_id = Column(BigInteger, ForeignKey('raw_requests.id'), nullable=False, index=True)
    ordinal = Column(Integer, nullable=False)
    source_job_id = Column(String(100), index=True)
    raw_json = Column(JSON, nullable=False)
    content_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=now)
    __table_args__ = (UniqueConstraint('raw_request_id', 'ordinal'),)


class Job(Base):
    __tablename__ = 'jobs'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    source_id = Column(Integer, ForeignKey('sources.id'), nullable=False)
    source_job_id = Column(String(100), nullable=False)
    title = Column(String(200), nullable=False)
    job_category = Column(String(100))
    company = Column(String(200))
    region_code = Column(String(50))
    region_raw = Column(JSON)
    region_name = Column(String(100))
    province = Column(String(50))
    salary_raw = Column(JSON)
    education_raw = Column(String(50))
    job_type_raw = Column(String(50))
    job_type = Column(String(50))
    job_category_code = Column(String(50))
    city = Column(String(50))
    district = Column(String(100))
    salary_min = Column(Integer)
    salary_max = Column(Integer)
    salary_months = Column(Integer)
    education = Column(String(50))
    experience_level = Column(String(50))
    description = Column(Text)
    publish_date = Column(Date)
    description_source = Column(String(20))
    description_status = Column(String(20))
    description_raw_record_id = Column(BigInteger, ForeignKey('raw_records.id'))
    raw_record_id = Column(BigInteger, ForeignKey('raw_records.id'), nullable=False)
    salary_valid = Column(Boolean, nullable=False)
    content_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)
    __table_args__ = (UniqueConstraint('source_id', 'source_job_id'),)


class Skill(Base):
    __tablename__ = 'skills'
    id = Column(Integer, primary_key=True)
    name = Column(String(100), unique=True, nullable=False)


class JobSkill(Base):
    __tablename__ = 'job_skills'
    job_id = Column(BigInteger, ForeignKey('jobs.id', ondelete='CASCADE'), primary_key=True)
    skill_id = Column(Integer, ForeignKey('skills.id'), primary_key=True)


class QualityIssue(Base):
    __tablename__ = 'data_quality_issues'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    raw_record_id = Column(BigInteger, ForeignKey('raw_records.id'), nullable=False, index=True)
    field_name = Column(String(100), nullable=False)
    issue_type = Column(String(100), nullable=False)
    original_value = Column(JSON)
    cleaned_value = Column(JSON)
    action = Column(String(100), nullable=False)
    severity = Column(String(30), nullable=False)
    created_at = Column(DateTime, default=now)
    __table_args__ = (UniqueConstraint('raw_record_id', 'field_name', 'issue_type'),)


class ImportRun(Base):
    __tablename__ = 'import_runs'
    id = Column(String(64), primary_key=True)
    collection_run_id = Column(String(64), ForeignKey('collection_runs.id'), nullable=False)
    started_at = Column(DateTime, default=now)
    ended_at = Column(DateTime)
    before_job_count = Column(Integer, default=0)
    after_job_count = Column(Integer, default=0)
    inserted_count = Column(Integer, default=0)
    updated_count = Column(Integer, default=0)
    skipped_count = Column(Integer, default=0)
    rejected_count = Column(Integer, default=0)
    status = Column(String(30), nullable=False)
    before_stats = Column(JSON)
    after_stats = Column(JSON)
    quality_summary = Column(JSON)
    error = Column(Text)


class BenchmarkRun(Base):
    __tablename__ = 'benchmark_runs'
    id = Column(String(64), primary_key=True)
    created_at = Column(DateTime, default=now)
    status = Column(String(30), nullable=False)
    result = Column(JSON)
    error = Column(Text)


class ImportCheckpoint(Base):
    __tablename__ = 'import_checkpoints'
    import_run_id = Column(String(64), ForeignKey('import_runs.id'), primary_key=True)
    last_raw_id = Column(BigInteger, nullable=False, default=0)
    upper_raw_id = Column(BigInteger, nullable=False)
    batch_size = Column(Integer, nullable=False)
    committed_batches = Column(Integer, nullable=False, default=0)


class JobRevision(Base):
    __tablename__ = 'job_revisions'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    job_id = Column(BigInteger, ForeignKey('jobs.id', ondelete='CASCADE'), nullable=False, index=True)
    import_run_id = Column(String(64), ForeignKey('import_runs.id'), nullable=False)
    before_raw_record_id = Column(BigInteger, ForeignKey('raw_records.id'), nullable=False)
    after_raw_record_id = Column(BigInteger, ForeignKey('raw_records.id'), nullable=False)
    before_description_raw_id = Column(BigInteger, ForeignKey('raw_records.id'))
    after_description_raw_id = Column(BigInteger, ForeignKey('raw_records.id'))
    changed_fields = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=now)


class User(Base):
    __tablename__ = 'users'
    id = Column(Integer, primary_key=True)
    username = Column(String(40), unique=True, nullable=False)
    password_hash = Column(String(256), nullable=False)
    is_admin = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=now)


class RawRedaction(Base):
    """Append-only safe view; original raw row and digest remain immutable."""
    __tablename__ = 'raw_redactions'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    raw_record_id = Column(BigInteger, ForeignKey('raw_records.id'), nullable=False, index=True)
    cleaning_version = Column(String(40), nullable=False)
    original_hash = Column(String(64), nullable=False)
    revised_hash = Column(String(64), nullable=False)
    safe_json = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    __table_args__ = (UniqueConstraint('raw_record_id','cleaning_version'),)


class ArtifactRedaction(Base):
    __tablename__ = 'artifact_redactions'
    id = Column(BigInteger, primary_key=True, autoincrement=True)
    raw_request_id = Column(BigInteger, ForeignKey('raw_requests.id'), index=True)
    original_path = Column(String(700), nullable=False)
    revised_path = Column(Text)
    quarantine_path = Column(Text, nullable=False)
    original_hash = Column(String(64), nullable=False)
    revised_hash = Column(String(64))
    cleaning_version = Column(String(40), nullable=False)
    created_at = Column(DateTime, default=now, nullable=False)
    __table_args__ = (UniqueConstraint('original_path','cleaning_version'),)

class UserSession(Base):
    __tablename__ = 'user_sessions'
    token_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False)
    expires_at = Column(DateTime, nullable=False)


class Favorite(Base):
    __tablename__ = 'favorites'
    user_id = Column(Integer, ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    job_id = Column(BigInteger, ForeignKey('jobs.id', ondelete='CASCADE'), primary_key=True)
    created_at = Column(DateTime, nullable=False, default=now)
