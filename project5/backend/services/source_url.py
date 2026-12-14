"""Normalize administrator-selected JSON sources; do not follow redirects."""
from urllib.parse import urlsplit, urlunsplit
from backend.config import SOURCE_BASE_URL

def normalize_source_url(value):
    value=value.strip()
    try:
        parsed=urlsplit(value)
        port=parsed.port
    except ValueError as exc:
        raise ValueError('网址或端口格式不正确') from exc
    if parsed.scheme not in ('http','https') or not parsed.hostname:
        raise ValueError('请输入完整的 http:// 或 https:// 数据源网址')
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError('网址不能包含账号密码、查询参数或片段；分页参数由采集器添加')
    if len(value)>450:
        raise ValueError('数据源网址过长')
    path=parsed.path.rstrip('/')
    if parsed.hostname.lower() in ('arbeitnow.com','www.arbeitnow.com'):
        if path not in ('','/api/job-board-api') or port not in (None,443):
            raise ValueError('Arbeitnow 请使用官网根网址或 /api/job-board-api')
        return 'https://www.arbeitnow.com/api/job-board-api'
    if parsed.hostname.lower() in ('ncss.cn','www.ncss.cn'):
        if path not in ('','/student/jobs/index.html','/student/jobs/jobslist/ajax') or port not in (None,443):
            raise ValueError('请使用国家大学生就业服务平台职位列表网址')
        return 'https://www.ncss.cn/student/jobs/jobslist/ajax/'
    if not path:
        path='/jobs'
    return urlunsplit((parsed.scheme,parsed.netloc.lower(),path,'',''))

def default_endpoint():
    return normalize_source_url(SOURCE_BASE_URL+'/jobs')
