"""Parse an authorized BOSS job-list response without retaining recruiter data.

This module has no network or browser access.  The response shape is based on
the public boss-zhipin-scraper source and must be checked against an authorized
sample before a live JobLens collector can use it.
"""

from __future__ import annotations

import re
from urllib.parse import quote


class BossResponseError(ValueError):
    """The response is restricted or is not a usable job-list page."""


def parse_joblist(payload: object) -> list[dict]:
    """Return only fields needed for JobLens; reject ambiguous responses.

    A nonzero response code is never treated as an empty successful page.
    Browser tokens and recruiter identifiers are intentionally discarded.
    """
    if not isinstance(payload, dict):
        raise BossResponseError("invalid_response")
    code = payload.get("code")
    if code not in (0, "0"):
        raise BossResponseError(f"source_rejected:{code}")
    data = payload.get("zpData")
    rows = data.get("jobList") if isinstance(data, dict) else None
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise BossResponseError("invalid_job_list")

    safe = []
    for row in rows:
        job_id = _value(row.get("encryptJobId"))
        title = _value(row.get("jobName"))
        if not job_id or not title or not re.fullmatch(r"[A-Za-z0-9_~+=-]{4,100}", job_id):
            raise BossResponseError("missing_or_invalid_job_identity")
        skills = row.get("skills")
        if skills is not None and (not isinstance(skills, list) or any(not isinstance(x, str) for x in skills)):
            raise BossResponseError("invalid_skills")
        safe.append({
            "source_job_id": job_id,
            "title": title,
            "company": _value(row.get("brandName")),
            "city": _value(row.get("cityName")),
            "district": _value(row.get("areaDistrict")),
            "business_district": _value(row.get("businessDistrict")),
            "salary_raw": _value(row.get("salaryDesc")),
            "education_raw": _value(row.get("jobDegree")),
            "experience_raw": _value(row.get("jobExperience")),
            "skills_raw": [_value(x) for x in skills or [] if _value(x)],
            "job_url": f"https://www.zhipin.com/job_detail/{quote(job_id)}.html",
        })
    return safe


def _value(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, (str, int)):
        raise BossResponseError("invalid_field_type")
    cleaned = str(value).strip()
    return cleaned or None
