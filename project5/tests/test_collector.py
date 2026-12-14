import asyncio
import time
import httpx
import pytest


def config(**kwargs):
    from backend.services.collector import CollectorConfig
    return CollectorConfig(rate_limit=1000, backoff=0, **kwargs)


@pytest.mark.parametrize('failure,reason', [('timeout', 'timeout'), (429, 'rate_limited'),
    (503, 'http_503'), ('connection', 'connection_error'), ('invalid', 'invalid_response')])
async def test_failure_is_logged_and_retried(failure, reason):
    from backend.services.collector import Collector
    attempts = []
    calls = 0

    async def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            if failure == 'timeout':
                raise httpx.ReadTimeout('injected', request=request)
            if failure == 'connection':
                raise httpx.ConnectError('injected', request=request)
            if failure == 'invalid':
                return httpx.Response(200, json={'data': 'wrong'})
            return httpx.Response(failure)
        return httpx.Response(200, json={'page': 1, 'page_size': 200, 'total': 1, 'data': [{'job_id': 'a'}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await Collector('http://source', config(), attempts.append).run(client)
    assert result['status'] == 'completed'
    assert result['raw_record_count'] == 1
    assert [a.failure_reason for a in attempts] == [reason, None]
    assert [a.retry_count for a in attempts] == [0, 1]


async def test_exhaustion_stops_after_three_attempts():
    from backend.services.collector import Collector
    attempts = []
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as client:
        result = await Collector('http://source', config(), attempts.append).run(client)
    assert result['status'] == 'failed'
    assert len(attempts) == 3
    assert attempts[-1].retry_exhausted
    assert attempts[-1].failure_reason == 'http_503'


async def test_bounded_concurrency_and_partial_failure():
    from backend.services.collector import Collector
    active = peak = 0
    async def handler(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.02)
        active -= 1
        page = int(request.url.params['page'])
        if page == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={'page': page, 'page_size': 200, 'total': 2000,
                                       'data': [{'job_id': f'{page}-{i}'} for i in range(200)]})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await Collector('http://source', config(concurrency=3)).run(client)
    assert 1 < peak <= 3
    assert result['status'] == 'partial_failed'
    assert result['failed_pages'] == 1
    assert result['success_pages'] == 9
    assert result['raw_record_count'] == 1800


async def test_rate_limiter_spaces_requests():
    from backend.services.collector import RateLimiter
    limiter = RateLimiter(20)
    moments = []
    async def task():
        await limiter.wait()
        moments.append(time.monotonic())
    await asyncio.gather(*(task() for _ in range(5)))
    assert all(b - a >= 0.045 for a, b in zip(moments, moments[1:]))


def test_invalid_settings():
    from backend.services.collector import CollectorConfig
    with pytest.raises(ValueError):
        CollectorConfig(concurrency=0)
