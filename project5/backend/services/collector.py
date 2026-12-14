"""有界 HTTP 采集。存储由 on_attempt 回调负责，便于复用文件与数据库证据层。"""
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import math
import time
from typing import Callable
from urllib.parse import urlsplit, parse_qs
import httpx
from backend.services.arbeitnow import is_arbeitnow
from backend.services.ncss import is_ncss, validate as validate_ncss


def utc_now():
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class CollectorConfig:
    concurrency: int = 5
    timeout: float = 2.0
    max_attempts: int = 3
    rate_limit: float = 8.0
    page_size: int = 200
    backoff: float = 0.5

    def __post_init__(self):
        if not 1 <= self.concurrency <= 20 or not 1 <= self.max_attempts <= 10:
            raise ValueError('concurrency 应为 1..20，max_attempts 应为 1..10')
        if not 0 < self.timeout <= 60 or not 0 < self.rate_limit <= 1000:
            raise ValueError('timeout 应为 (0,60]，rate_limit 应为 (0,1000]')
        if not 1 <= self.page_size <= 1000 or self.backoff < 0:
            raise ValueError('page_size 应为 1..1000，backoff 不可为负')


@dataclass
class RequestAttempt:
    page: int
    request_url: str
    collected_at: str
    http_status: int | None
    elapsed_ms: float
    response_size: int
    record_count: int
    response_hash: str | None
    success: bool
    failure_reason: str | None
    retry_count: int
    retry_exhausted: bool
    raw_file_path: str | None = None
    body: bytes = field(default=b'', repr=False)


class RateLimiter:
    """全局请求起始间隔，重试也必须经过此处，不允许突发令牌。"""
    def __init__(self, rate):
        self.interval = 1 / rate
        self.lock = asyncio.Lock()
        self.next_time = 0.0

    async def wait(self):
        async with self.lock:
            await asyncio.sleep(max(0, self.next_time - time.monotonic()))
            self.next_time = time.monotonic() + self.interval


class Collector:
    def __init__(self, base_url: str, config: CollectorConfig | None = None,
                 on_attempt: Callable[[RequestAttempt], None] | None = None,
                 on_progress: Callable[[dict], None] | None = None, endpoint_url: str | None = None,
                 scope: str = 'first_page_snapshot', max_pages: int = 100):
        self.base_url = base_url.rstrip('/')
        self.endpoint_url = endpoint_url or self.base_url + '/jobs'
        self.arbeitnow = is_arbeitnow(self.endpoint_url)
        self.ncss = is_ncss(self.endpoint_url)
        self.config = config or (CollectorConfig(concurrency=1, timeout=25, rate_limit=1, page_size=250) if self.arbeitnow else CollectorConfig(concurrency=1,timeout=25,rate_limit=1,page_size=10) if self.ncss else CollectorConfig())
        self.on_attempt = on_attempt or (lambda attempt: None)
        self.on_progress = on_progress or (lambda result: None)
        self.semaphore = asyncio.Semaphore(self.config.concurrency)
        self.limiter = RateLimiter(self.config.rate_limit)
        self.expected_total = None
        if scope not in ('first_page_snapshot', 'all_pages') or type(max_pages) is not int or not 1 <= max_pages <= 500:
            raise ValueError('采集范围无效或最大页数不在 1..500')
        self.scope, self.max_pages = scope, max_pages

    def _validate(self, response, page):
        data = response.json()
        if self.ncss:
            return validate_ncss(data,page,self.config.page_size,self.expected_total)
        if self.arbeitnow:
            rows = data.get('data') if isinstance(data, dict) else None
            if not isinstance(rows, list) or len(rows) > 1000 or not all(isinstance(r, dict) and isinstance(r.get('slug'), str) for r in rows):
                raise ValueError('Arbeitnow 响应格式错误')
            has_next = False
            if self.scope == 'all_pages':
                links, meta = data.get('links'), data.get('meta')
                if not isinstance(links, dict) or 'next' not in links or not isinstance(meta, dict) or meta.get('current_page') != page:
                    raise ValueError('分页元数据缺失或页码不匹配')
                following = links['next']
                if following is not None:
                    if not isinstance(following, str):
                        raise ValueError('下一页格式错误')
                    parsed = urlsplit(following)
                    if (parsed.scheme != 'https' or parsed.netloc != 'www.arbeitnow.com'
                        or parsed.path != '/api/job-board-api' or parsed.fragment
                        or parse_qs(parsed.query) != {'page':[str(page + 1)]}):
                        raise ValueError('下一页地址或页码异常')
                    has_next = True
            return {'page': page, 'page_size': self.config.page_size, 'total': len(rows), 'data': rows, 'has_next':has_next}
        if not isinstance(data, dict) or data.get('page') != page or data.get('page_size') != self.config.page_size:
            raise ValueError('分页响应结构错误')
        total = data.get('total')
        rows = data.get('data')
        if type(total) is not int or not 0 <= total <= 1_000_000:
            raise ValueError('total 无效或超出受控采集范围')
        if self.expected_total is not None and total != self.expected_total:
            raise ValueError('采集期间数据源规模变化')
        expected = max(0, min(self.config.page_size, total - (page - 1) * self.config.page_size))
        if not isinstance(rows, list) or len(rows) != expected or not all(isinstance(r, dict) for r in rows):
            raise ValueError('data 记录类型或数量错误')
        return data

    def request_params(self, page):
        if self.ncss:
            return {'offset':page,'limit':self.config.page_size}
        if self.arbeitnow:
            return {'page':page}
        return {'page':page,'page_size':self.config.page_size}

    async def fetch_page(self, client, page):
        params = self.request_params(page)
        url = str(httpx.URL(self.endpoint_url, params=params))
        for attempt_no in range(self.config.max_attempts):
            response = None
            data = None
            reason = None
            retry_after = 0.0
            async with self.semaphore:
                await self.limiter.wait()
                started = time.perf_counter()
                collected_at = utc_now()
                try:
                    response = await client.get(url, timeout=self.config.timeout)
                    if response.status_code == 429:
                        reason = 'rate_limited'
                        try:
                            retry_after = min(5.0, max(0, float(response.headers.get('Retry-After', '0'))))
                        except ValueError:
                            pass
                    elif response.status_code != 200:
                        reason = f'http_{response.status_code}'
                    else:
                        data = self._validate(response, page)
                except httpx.TimeoutException:
                    reason = 'timeout'
                except httpx.RequestError:
                    reason = 'connection_error'
                except (ValueError, TypeError):
                    reason = 'invalid_response'
                elapsed = (time.perf_counter() - started) * 1000
            body = response.content if response is not None else b''
            self.on_attempt(RequestAttempt(page=page, request_url=url, collected_at=collected_at,
                http_status=response.status_code if response is not None else None,
                elapsed_ms=round(elapsed, 3), response_size=len(body),
                record_count=len(data['data']) if data is not None else 0,
                response_hash=hashlib.sha256(body).hexdigest() if response is not None else None,
                success=data is not None, failure_reason=reason, retry_count=attempt_no,
                retry_exhausted=data is None and attempt_no == self.config.max_attempts - 1, body=body))
            if data is not None:
                return data
            if attempt_no + 1 < self.config.max_attempts:
                await asyncio.sleep(max(retry_after, self.config.backoff * 2 ** attempt_no))
        return None

    async def run(self, client=None):
        if client is None:
            async with httpx.AsyncClient(trust_env=False,
                    limits=httpx.Limits(max_connections=self.config.concurrency)) as owned:
                return await self.run(owned)
        if self.arbeitnow or self.ncss:
            return await self._run_external(client)
        state = dict(status='running', started_at=utc_now(), ended_at=None, total_pages=None,
                     success_pages=0, failed_pages=0, processed_pages=0, raw_record_count=0)
        self.on_progress(state.copy())

        def complete_page(data):
            state['processed_pages'] += 1
            state['success_pages' if data is not None else 'failed_pages'] += 1
            if data is not None:
                state['raw_record_count'] += len(data['data'])
            self.on_progress(state.copy())

        first = await self.fetch_page(client, 1)
        complete_page(first)
        if first is None:
            state.update(status='failed', ended_at=utc_now())
            self.on_progress(state.copy())
            return state
        self.expected_total = first['total']
        state['total_pages'] = 1 if self.arbeitnow else max(1, math.ceil(first['total'] / self.config.page_size))
        pages = asyncio.Queue()
        for page in range(2, state['total_pages'] + 1):
            pages.put_nowait(page)

        async def worker():
            while True:
                try:
                    page = pages.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    complete_page(await self.fetch_page(client, page))
                finally:
                    pages.task_done()

        # 只创建固定数量工作任务，不为每页创建 coroutine/task。
        async with asyncio.TaskGroup() as group:
            for _ in range(self.config.concurrency):
                group.create_task(worker())
        state.update(status='partial_failed' if state['failed_pages'] else 'completed', ended_at=utc_now())
        self.on_progress(state.copy())
        return state

    async def _run_external(self, client):
        state = dict(status='running', started_at=utc_now(), ended_at=None, total_pages=None,
                     success_pages=0, failed_pages=0, processed_pages=0, raw_record_count=0,
                     stop_reason=None)
        self.on_progress(state.copy())
        fingerprints = set()
        limit = 1 if self.scope == 'first_page_snapshot' else self.max_pages
        for page in range(1, limit + 1):
            data = await self.fetch_page(client, page)
            state['processed_pages'] += 1
            if data is None:
                state['failed_pages'] += 1
                state.update(status='partial_failed' if state['success_pages'] else 'failed', stop_reason='request_failed')
                break
            if self.ncss:
                self.expected_total=data['total']
                state['total_pages']=data['total_pages']
            state['success_pages'] += 1
            state['raw_record_count'] += len(data['data'])
            fingerprint = hashlib.sha256('\n'.join(sorted(r['jobId' if self.ncss else 'slug'] for r in data['data'])).encode()).hexdigest()
            if fingerprint in fingerprints:
                state.update(status='partial_failed', stop_reason='repeated_page')
                break
            fingerprints.add(fingerprint)
            if self.scope == 'first_page_snapshot':
                state.update(status='completed', total_pages=page, stop_reason='first_page_snapshot')
                break
            if not data['has_next']:
                state.update(status='completed', total_pages=page, stop_reason='last_page')
                break
            if not data['data']:
                state.update(status='partial_failed', stop_reason='empty_page_with_next')
                break
            if page == limit:
                state.update(status='partial_failed', stop_reason='max_pages_reached')
                break
            self.on_progress(state.copy())
        state['ended_at'] = utc_now()
        self.on_progress(state.copy())
        return state
