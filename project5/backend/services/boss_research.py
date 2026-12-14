"""Bounded BOSS research collection through a manually logged-in local browser.

The vendored CDP reader observes the browser's own list response.  Only a
minimized snapshot reaches JobLens storage; no cookies, recruiter details, or
browser security context are persisted. This is deliberately separate from
the MOHRSS campaign and its public statistics.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from backend.config import RAW_DIR, ROOT
from backend.database import Session
from backend.models import CollectionRun, ImportRun, Job, JobRevision, QualityIssue, RawRecord, RawRequest, Source, now
from backend.services.boss_adapter import BossResponseError, parse_joblist
from backend.services.evidence import new_run_id
from backend.services.job_merge import merge_candidate
from backend.services.locking import exclusive_work


SOURCE_NAME = "boss_zhipin_research"
MAX_RESEARCH_PAGES = 100
VENDOR_SCRIPT = ROOT / "vendor" / "boss-zhipin-scraper" / "scripts" / "boss_cdp_raw.py"
SALARY_RANGE = re.compile(r"^(\d{1,3})-(\d{1,3})K(?:[·・](\d{1,2})薪)?$", re.I)


def _vendor():
    if not VENDOR_SCRIPT.is_file():
        raise RuntimeError("BOSS CDP reader is not installed")
    spec = importlib.util.spec_from_file_location("joblens_boss_cdp", VENDOR_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _salary(value):
    match = SALARY_RANGE.fullmatch(value or "")
    if not match:
        return None, None, None
    low, high = int(match[1]) * 1000, int(match[2]) * 1000
    if low > high:
        return None, None, None
    return low, high, int(match[3]) if match[3] else None


def _candidate(row, raw_id):
    low, high, months = _salary(row["salary_raw"])
    return dict(source_job_id=row["source_job_id"], title=row["title"], company=row["company"],
        region_code=None, region_raw={"city":row["city"],"district":row["district"],
            "business_district":row["business_district"]},
        region_name=row["city"], province=None, city=row["city"], district=row["district"],
        salary_raw=row["salary_raw"], salary_min=low, salary_max=high,
        salary_months=months, salary_valid=low is not None,
        education_raw=row["education_raw"], education=row["education_raw"],
        job_type_raw=None, job_type=None, job_category_code=None, job_category=None,
        experience_level=row["experience_raw"], description=None, description_source=None,
        description_status="missing", description_raw_record_id=None, publish_date=None,
        raw_record_id=raw_id, skills=[])


def _persist_page(run_id, page, rows, path, safe_bytes, observed_seconds,
                  response_size, response_hash, evidence_kind, collected_at):
    if not rows:
        raise BossResponseError("empty_page")
    ids = [row["source_job_id"] for row in rows]
    if len(ids) != len(set(ids)):
        raise BossResponseError("duplicate_ids_within_page")

    with Session.begin() as db:
        run = db.get(CollectionRun, run_id)
        if run is None or run.config.get("mode") != "boss_research":
            raise ValueError("not_a_boss_research_run")
        if db.scalar(select(RawRequest.id).where(
            RawRequest.collection_run_id == run_id, RawRequest.page == page,
            RawRequest.success == True)) is not None:
            raise ValueError("page_already_imported")
        earlier = set(db.scalars(select(RawRecord.source_job_id).join(RawRequest).where(
            RawRequest.collection_run_id == run_id, RawRequest.success == True)))
        # A later page can repeat page 1 even after several distinct pages.
        # Stop when the new page contributes no new job IDs.
        if earlier and set(ids).issubset(earlier):
            raise BossResponseError("repeated_page_stop")
        import_run = db.get(ImportRun, run.config["import_run_id"])
        source_id = run.source_id
        previous_attempt = db.scalar(select(func.max(RawRequest.retry_count)).where(
            RawRequest.collection_run_id == run_id, RawRequest.page == page))
        req = RawRequest(collection_run_id=run_id, page=page,
            request_url=run.config["search_page_url"].replace("page=1", f"page={page}"),
            collected_at=collected_at, http_status=None, elapsed_ms=observed_seconds * 1000,
            response_size=response_size, record_count=len(rows),
            response_hash=response_hash, raw_file_path=str(path),
            success=True, failure_reason=None,
            retry_count=0 if previous_attempt is None else previous_attempt + 1,
            evidence_kind=evidence_kind,
            artifact_hash=hashlib.sha256(safe_bytes).hexdigest())
        db.add(req)
        db.flush()
        for ordinal, row in enumerate(rows, 1):
            row_bytes = json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8")
            raw = RawRecord(raw_request_id=req.id, ordinal=ordinal,
                source_job_id=row["source_job_id"], raw_json=row,
                content_hash=hashlib.sha256(row_bytes).hexdigest())
            db.add(raw)
            db.flush()
            candidate = _candidate(row, raw.id)
            prior = db.scalar(select(Job).where(Job.source_id == source_id,
                Job.source_job_id == row["source_job_id"]).with_for_update())
            fields, changed, digest = merge_candidate(candidate, prior)
            if prior is None:
                db.add(Job(**{key:value for key,value in fields.items() if key != "skills"},
                    source_id=source_id, content_hash=digest))
                import_run.inserted_count += 1
            elif changed:
                db.add(JobRevision(job_id=prior.id, import_run_id=import_run.id,
                    before_raw_record_id=prior.raw_record_id, after_raw_record_id=raw.id,
                    before_description_raw_id=prior.description_raw_record_id,
                    after_description_raw_id=fields.get("description_raw_record_id"),
                    changed_fields=changed))
                for key, value in fields.items():
                    if key != "skills":
                        setattr(prior, key, value)
                prior.content_hash = digest
                import_run.updated_count += 1
            else:
                import_run.skipped_count += 1
            if candidate["salary_min"] is None:
                db.add(QualityIssue(raw_record_id=raw.id, field_name="salary_raw",
                    issue_type="unsupported_salary_format", original_value=row["salary_raw"],
                    action="exclude_from_salary_statistics", severity="warning"))
        run.processed_pages += 1
        run.success_pages += 1
        run.raw_record_count += len(rows)
        run.config = {**run.config,
            "last_success_page": max(page, run.config.get("last_success_page", 0)),
            "completed_pages": sorted(set(run.config.get("completed_pages", [])) | {page})}
        import_run.after_job_count = db.scalar(select(func.count()).select_from(Job).where(Job.source_id == source_id))


def _save_page(run_id, page, payload, observed_seconds):
    rows = parse_joblist(payload)
    safe_bytes = json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")
    response_bytes = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    folder = RAW_DIR / run_id
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"page_{page:03d}.safe.json"
    with path.open("xb") as stream:
        stream.write(safe_bytes)
    _persist_page(run_id, page, rows, path, safe_bytes, observed_seconds,
        len(response_bytes), hashlib.sha256(response_bytes).hexdigest(),
        "cdp_safe_page", now())
    if isinstance(payload.get('zpData'), dict) and payload['zpData'].get('hasMore') is False:
        with Session.begin() as db:
            run = db.get(CollectionRun, run_id)
            run.config = {**run.config, 'source_exhausted': True, 'last_available_page': page}


def recover_failed_snapshot(run_id: str, page: int = 1) -> int:
    """Finish a failed DB write from the saved minimized page, without network access.

    The original browser response and its timing are not recoverable from the
    safe snapshot, so the recovered request explicitly leaves those fields
    unknown rather than presenting the snapshot hash as an HTTP response hash.
    """
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", run_id) or not 1 <= page <= MAX_RESEARCH_PAGES:
        raise ValueError("invalid_recovery_target")
    path = RAW_DIR / run_id / f"page_{page:03d}.safe.json"
    safe_bytes = path.read_bytes()
    rows = json.loads(safe_bytes)
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("invalid_safe_snapshot")
    # The saved artifact contains only the adapter's allowed fields. Never
    # persist a modified or expanded file under the old safe-snapshot name.
    for row in rows:
        if set(row) != {"source_job_id", "title", "company", "city", "district",
                        "business_district", "salary_raw", "education_raw",
                        "experience_raw", "skills_raw", "job_url"}:
            raise ValueError("unexpected_safe_snapshot_fields")
    collected_at = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).replace(tzinfo=None)
    with exclusive_work():
        with Session() as db:
            run = db.get(CollectionRun, run_id)
            if run is None or run.config.get("mode") != "boss_research" or run.status != "partial_failed":
                raise ValueError("run_not_recoverable")
            original_error = run.error
        _persist_page(run_id, page, rows, path, safe_bytes, 0, len(safe_bytes),
            None, "cdp_safe_recovery", collected_at)
        with Session.begin() as db:
            run = db.get(CollectionRun, run_id)
            imported = db.get(ImportRun, run.config["import_run_id"])
            run.config = {**run.config, "offline_recovery": {
                "page": page, "recovered_at": now().isoformat(),
                "original_db_error": original_error,
                "snapshot_sha256": hashlib.sha256(safe_bytes).hexdigest(),
                "note": "Original HTTP status, bytes, hash and timing unavailable from safe snapshot"}}
            run.status = "completed" if run.success_pages == run.total_pages else "partial_failed"
            run.error = None if run.status == "completed" else "incomplete_after_recovery"
            run.ended_at = now()
            imported.status = "completed"
            imported.error = None
            imported.ended_at = now()
    return len(rows)


def collect_small_sample(keyword: str, city: str, max_pages: int = 1, cdp_port: int = 9222, concurrency: int = 1) -> str:
    """Run a bounded list sample; a person must sign in to the dedicated browser."""
    if len(keyword) > 80:
        raise ValueError("岗位关键词不能超过80字")
    if len(city) > 40:
        raise ValueError("城市不能超过40字")
    if not 1 <= max_pages <= MAX_RESEARCH_PAGES or cdp_port != 9222:
        raise ValueError(f"研究测试最多{MAX_RESEARCH_PAGES}页，CDP只使用本机9222端口")
    if concurrency not in (1, 2):
        raise ValueError('BOSS 并发上限须为1或2')
    reader = _vendor()
    run_id, import_id = new_run_id(), new_run_id()
    city_name, city_code = reader.resolve_city(city.strip())
    input_keyword = keyword.strip()
    keyword = input_keyword or (city_name or city.strip())
    search_url = reader.build_search_url(keyword.strip(), city_code, 1, {})
    with exclusive_work():
        with Session.begin() as db:
            source = db.scalar(select(Source).where(Source.name == SOURCE_NAME))
            if source is None:
                source = Source(name=SOURCE_NAME, base_url="https://www.zhipin.com",
                    description="学术研究小样本；人工登录浏览器，仅保存安全字段")
                db.add(source)
                db.flush()
            before = db.scalar(select(func.count()).select_from(Job).where(Job.source_id == source.id))
            db.add(CollectionRun(id=run_id, source_id=source.id, status="running",
                total_pages=max_pages, success_pages=0, failed_pages=0, processed_pages=0,
                raw_record_count=0, config={"mode":"boss_research", "keyword":keyword.strip(),
                    "input_keyword":input_keyword,"keyword_from_city":bool(not input_keyword and city.strip()),
                    "city":city_name, "max_pages":max_pages, "import_run_id":import_id,
                    "search_page_url":search_url, "cdp_port":cdp_port,
                    "concurrency":concurrency,"pagination_mode":"scroll_pipeline",
                    "request_url_kind":"logical_page_reference_not_actual_http_url",
                    "start_interval_seconds":12 if concurrency>1 else None}))
            db.add(ImportRun(id=import_id, collection_run_id=run_id, status="running",
                before_job_count=before, after_job_count=before))

        last_observation = time.perf_counter()
        def page_callback(page, payload):
            nonlocal last_observation
            elapsed = time.perf_counter() - last_observation
            _save_page(run_id, page, payload, elapsed)
            last_observation = time.perf_counter()

        def failure_callback(page, reason):
            with Session.begin() as db:
                run = db.get(CollectionRun, run_id)
                if db.scalar(select(RawRequest.id).where(RawRequest.collection_run_id==run_id,
                    RawRequest.page==page)) is not None:
                    return
                db.add(RawRequest(collection_run_id=run_id,page=page,
                    request_url=search_url.replace('page=1',f'page={page}'),
                    collected_at=now(),http_status=None,elapsed_ms=0,response_size=0,
                    record_count=0,success=False,failure_reason=reason,retry_count=0,
                    evidence_kind='cdp_failure_no_http_metrics'))
                run.failed_pages+=1
                run.processed_pages+=1

        try:
            # No DOM fallback, detail crawling, cookie copying, or result export.
            if concurrency > 1:
                from backend.services.boss_scroll import collect_scroll_pages
                collect_scroll_pages(reader,keyword.strip(),city_code,max_pages,cdp_port,concurrency,
                    lambda page,payload,elapsed: _save_page(run_id,page,payload,elapsed),
                    failure_callback)
            else:
                reader.scrape_list(keyword.strip(), city.strip(), max_pages, {}, None,
                    cdp_port=cdp_port, allow_dom_fallback=False,
                    page_callback=page_callback, save_results=False)
        except Exception as exc:
            with Session.begin() as db:
                run = db.get(CollectionRun, run_id)
                run.status = "partial_failed"
                run.error = str(exc)[:100] if isinstance(exc, BossResponseError) else type(exc).__name__
                run.ended_at = now()
                imported = db.get(ImportRun, import_id)
                imported.status = "failed"
                imported.error = type(exc).__name__
                imported.ended_at = now()
            raise
        else:
            with Session.begin() as db:
                run = db.get(CollectionRun, run_id)
                run.status = "completed" if run.success_pages == max_pages or run.config.get('source_exhausted') else "partial_failed"
                run.error = None if run.status == "completed" else "incomplete_or_access_restricted"
                run.ended_at = now()
                imported = db.get(ImportRun, import_id)
                imported.status = "completed" if run.success_pages else "failed"
                imported.ended_at = now()
    return run_id
