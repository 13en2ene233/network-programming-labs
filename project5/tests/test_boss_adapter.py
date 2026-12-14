import pytest

from backend.services.boss_adapter import BossResponseError, parse_joblist


def test_parse_authorized_joblist_minimizes_recruiter_data():
    rows = parse_joblist({"code": 0, "zpData": {"jobList": [{
        "encryptJobId": "abc12345", "jobName": "Python工程师", "brandName": "示例公司",
        "salaryDesc": "15-25K·13薪", "cityName": "杭州", "areaDistrict": "余杭区",
        "jobDegree": "本科", "jobExperience": "1-3年", "skills": ["Python", "MySQL"],
        "bossName": "不应保存的联系人", "encryptBossId": "secret", "securityId": "secret",
        "lid": "secret", "bossTitle": "招聘经理",
    }]}})
    assert rows[0]["source_job_id"] == "abc12345"
    assert rows[0]["salary_raw"] == "15-25K·13薪"
    assert rows[0]["job_url"].endswith("/abc12345.html")
    assert not any(key in rows[0] for key in ("bossName", "encryptBossId", "securityId", "lid", "bossTitle"))


@pytest.mark.parametrize("payload", [
    {"code": 37, "message": "环境存在异常"},
    {"code": 0, "zpData": {}},
    {"code": 0, "zpData": {"jobList": [{"jobName": "无ID"}]}},
])
def test_restriction_or_bad_page_is_never_success(payload):
    with pytest.raises(BossResponseError):
        parse_joblist(payload)


def test_salary_parsing_keeps_unknown_formats_out_of_statistics():
    from backend.services.boss_research import _salary
    assert _salary("15-25K·13薪") == (15000, 25000, 13)
    assert _salary("200-300元/天") == (None, None, None)
    assert _salary("面议") == (None, None, None)


def test_admin_research_route_enforces_hundred_page_limit_without_network(monkeypatch):
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.routers import admin
    from backend.routers.auth import require_admin
    called = []
    app.dependency_overrides[require_admin] = lambda: object()
    monkeypatch.setattr(admin, "start", lambda action, fn, *args: called.append(args) or {"accepted": True})
    try:
        client = TestClient(app)
        assert client.post("/api/admin/boss/collect", json={"keyword": "Python", "city": "杭州", "max_pages": 10}).status_code == 202
        assert called == [("Python", "杭州", 10, 9222, 2)]
        assert client.post("/api/admin/boss/collect", json={"max_pages": 2}).status_code == 202
        assert called[-1] == ("", "", 2, 9222, 2)
        assert client.post("/api/admin/boss/collect", json={"keyword": "", "city": ""}).status_code == 202
        assert called[-1] == ("", "", 1, 9222, 2)
        assert client.post("/api/admin/boss/collect", json={"keyword": "Python", "city": "杭州", "max_pages": 100}).status_code == 202
        assert called[-1] == ("Python", "杭州", 100, 9222, 2)
        assert client.post("/api/admin/boss/collect", json={"keyword": "Python", "city": "杭州", "max_pages": 101}).status_code == 422
        assert client.post("/api/admin/boss/collect", json={"max_pages": 0}).status_code == 422
        assert client.post("/api/admin/boss/collect", json={"keyword": "Python", "city": "杭州", "concurrency": 3}).status_code == 422
    finally:
        app.dependency_overrides.clear()


def test_small_sample_flows_into_isolated_source_without_network(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from sqlalchemy import BigInteger, create_engine, select, func
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.orm import sessionmaker
    from backend.models import Base, CollectionRun, Job, RawRecord, RawRequest, Source
    from backend.services import boss_research

    @compiles(BigInteger, "sqlite")
    def _sqlite_identity(_type, _compiler, **_kwargs):
        return "INTEGER"

    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(engine, expire_on_commit=False)
    payload = {"code":0,"zpData":{"jobList":[{
        "encryptJobId":"abc12345", "jobName":"Python工程师", "brandName":"示例公司",
        "salaryDesc":"15-25K·13薪", "cityName":"杭州", "areaDistrict":"余杭区",
        "jobDegree":"本科", "jobExperience":"1-3年", "skills":["Python"],
        "bossName":"不应保存的联系人", "securityId":"secret",
    }]}}

    class Reader:
        @staticmethod
        def resolve_city(value):
            return value, "101210100"
        @staticmethod
        def build_search_url(keyword, city_code, page, filters):
            return f"https://www.zhipin.com/web/geek/job?query={keyword}&city={city_code}&page={page}"
        @staticmethod
        def scrape_list(keyword, city, pages, filters, output, **kwargs):
            kwargs["page_callback"](1, payload)

    monkeypatch.setattr(boss_research, "Session", session)
    monkeypatch.setattr(boss_research, "RAW_DIR", tmp_path)
    monkeypatch.setattr(boss_research, "exclusive_work", nullcontext)
    monkeypatch.setattr(boss_research, "_vendor", lambda: Reader)
    first = boss_research.collect_small_sample("Python", "杭州")
    second = boss_research.collect_small_sample("Python", "杭州")
    with session() as db:
        source = db.scalar(select(Source).where(Source.name == boss_research.SOURCE_NAME))
        assert db.scalar(select(func.count()).select_from(Job).where(Job.source_id == source.id)) == 1
        assert db.scalar(select(func.count()).select_from(RawRecord)) == 2
        assert db.scalar(select(func.count()).select_from(RawRequest)) == 2
        assert db.get(CollectionRun, first).status == "completed"
        assert db.get(CollectionRun, second).status == "completed"
        job = db.scalar(select(Job).where(Job.source_id == source.id))
        assert (job.salary_min, job.salary_max, job.salary_months) == (15000, 25000, 13)
        assert "联系人" not in str(db.scalar(select(RawRecord.raw_json)))
        from backend.schemas.filters import JobFilters
        from backend.services.queries import jobs_page
        from backend.routers.jobs import detail
        from backend.routers.trace import job_raw
        assert jobs_page(db, JobFilters())["total"] == 0
        assert jobs_page(db, JobFilters(source="boss_zhipin_research"))["total"] == 1
        assert detail(job.id, db)["source_job_id"] == "abc12345"
        assert job_raw(job.id, db)["original_job_url"].endswith("/abc12345.html")

    # A database failure after the minimized artifact is written can be
    # repaired offline. Recovery must not request the website again.
    with monkeypatch.context() as patch:
        patch.setattr(boss_research, "_persist_page", lambda *args: (_ for _ in ()).throw(RuntimeError("db_write_failed")))
        with pytest.raises(RuntimeError, match="db_write_failed"):
            boss_research.collect_small_sample("Python", "杭州")
    with session() as db:
        failed = db.scalar(select(CollectionRun).where(CollectionRun.status == "partial_failed"))
        assert failed.error == "RuntimeError"
        failed_id = failed.id
    assert boss_research.recover_failed_snapshot(failed_id) == 1
    with session() as db:
        assert db.get(CollectionRun, failed_id).status == "completed"
        assert db.scalar(select(func.count()).select_from(Job).where(Job.source_id == source.id)) == 1
        assert db.scalar(select(func.count()).select_from(RawRecord)) == 3
        recovered = db.scalar(select(RawRequest).where(RawRequest.collection_run_id == failed_id))
        assert recovered.evidence_kind == "cdp_safe_recovery"
        assert recovered.response_hash is None
    with pytest.raises(ValueError, match="run_not_recoverable"):
        boss_research.recover_failed_snapshot(failed_id)

    second_page = {"code": 0, "zpData": {"jobList": [{
        **payload["zpData"]["jobList"][0], "encryptJobId": "abc54321"
    }]}}
    class RepeatingReader(Reader):
        @staticmethod
        def scrape_list(keyword, city, pages, filters, output, **kwargs):
            for number, page_payload in enumerate((payload, second_page, payload), 1):
                kwargs["page_callback"](number, page_payload)

    monkeypatch.setattr(boss_research, "_vendor", lambda: RepeatingReader)
    with pytest.raises(BossResponseError, match="repeated_page_stop"):
        boss_research.collect_small_sample("Python", "杭州", max_pages=3)
    with session() as db:
        repeat_run = db.scalar(select(CollectionRun).where(CollectionRun.status == "partial_failed"))
        assert repeat_run.success_pages == 2
        assert db.scalar(select(func.count()).select_from(RawRequest).where(
            RawRequest.collection_run_id == repeat_run.id)) == 2

    # Concurrent fetches still persist on the coordinator's DB session.
    from backend.services import boss_scroll
    from backend.models import ImportRun
    def offline_stream(reader, keyword, city, pages, port, stop, interval):
        assert keyword == expected_keyword
        yield 1, payload, 0.01
        yield 2, second_page, 0.01
    monkeypatch.setattr(boss_scroll, "browser_stream", offline_stream)
    for entered_keyword, entered_city, expected_keyword in [('   ', '   ', ''), ('   ', '杭州', '杭州'), ('销售', '杭州', '销售')]:
        concurrent_run = boss_research.collect_small_sample(entered_keyword, entered_city, max_pages=2, concurrency=2)
        with session() as db:
            run = db.get(CollectionRun, concurrent_run)
            imported = db.get(ImportRun, run.config["import_run_id"])
            assert run.status == "completed"
            assert run.config["keyword"] == expected_keyword
            assert run.config['input_keyword'] == entered_keyword.strip()
            assert run.config['keyword_from_city'] == bool(not entered_keyword.strip() and entered_city.strip())
            assert run.success_pages == 2
            assert run.config["completed_pages"] == [1, 2]
            assert run.config["last_success_page"] == 2
            assert imported.inserted_count == 0
            assert imported.skipped_count == 2
            assert db.scalar(select(func.count()).select_from(Job)) == 2
            requests = list(db.scalars(select(RawRequest).where(RawRequest.collection_run_id == concurrent_run)))
            assert len(requests) == 2
            assert all(req.artifact_hash and req.response_hash for req in requests)


@pytest.mark.parametrize("keyword,city,expected", [
    ("", "", {"page": ["2"]}),
    ("Python", "", {"page": ["2"], "query": ["Python"]}),
    ("", "101210100", {"page": ["2"], "city": ["101210100"]}),
])
def test_optional_search_filters_omit_unspecified_parameters(keyword, city, expected):
    from urllib.parse import urlsplit, parse_qs
    from backend.services.boss_research import _vendor, VENDOR_SCRIPT
    if not VENDOR_SCRIPT.is_file():
        pytest.skip('Optional third-party browser reader not bundled')
    reader = _vendor()
    assert reader.resolve_city("") == ("", "")
    assert urlsplit(reader.build_search_url(keyword, city, 2, {})).path == ('/web/geek/job' if keyword or city else '/web/geek/jobs')
    assert parse_qs(urlsplit(reader.build_search_url(keyword, city, 2, {})).query) == expected


def test_capture_accepts_recommendation_and_search_only():
    from backend.services.boss_research import _vendor, VENDOR_SCRIPT
    if not VENDOR_SCRIPT.is_file():
        pytest.skip('Optional third-party browser reader not bundled')
    capture = _vendor().NetworkJoblistCapture
    assert capture._is_joblist_url('https://www.zhipin.com/wapi/zpgeek/pc/recommend/job/list.json?page=1')
    assert capture._is_joblist_url('https://www.zhipin.com/wapi/zpgeek/search/joblist.json?page=1')
    assert not capture._is_joblist_url('https://www.zhipin.com/wapi/zpgeek/job/detail.json')
