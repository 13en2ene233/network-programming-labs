"""Bounded browser-page collection, with independent CDP connections per worker.

No request injection, browser identity changes, or visibility overrides.
Page numbers are confirmed from the browser's actual list request.
"""
import threading
import time
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit, parse_qs

from backend.services.boss_adapter import BossResponseError, parse_joblist


def confirmed_request_page(request):
    """Read confirmed page field from query or POST data, without retaining tokens."""
    values = list(parse_qs(urlsplit(request.get('url', '')).query).get('page', []))
    body = request.get('postData')
    if body and request.get('method') == 'POST':
        try:
            data = json.loads(body)
        except ValueError:
            data = parse_qs(body)
        if isinstance(data, dict) and 'page' in data:
            raw = data['page']
            values.extend(str(value) for value in (raw if isinstance(raw, list) else [raw]))
    if not values or any(not value.isdigit() for value in values) or len(set(values)) != 1:
        raise BossResponseError('request_page_unconfirmed')
    return int(values[0])


class StartGate:
    def __init__(self, interval=12):
        self.interval = interval
        self.lock = threading.Lock()
        self.foreground_lock = threading.Lock()
        self.next_start = 0.0

    def wait(self, stop):
        with self.lock:
            if stop.wait(max(0, self.next_start - time.monotonic())):
                return False
            if stop.is_set():
                return False
            self.next_start = time.monotonic() + self.interval
            return True


def browser_page(reader, keyword, city_code, page, port, stop, gate):
    if not gate.wait(stop):
        return None
    started = time.perf_counter()
    cdp = None
    target = None
    try:
        cdp = reader.CDPSession(port)
        # Foreground target creation uses the browser's normal state; never
        # call the vendor background visibility/focus override.
        target, sid = reader.create_page_session(cdp, background=False)
        class RestrictedCapture(reader.NetworkJoblistCapture):
            def _next_completed(self):
                for ev in cdp.events:
                    if ev.get('sessionId') != sid:
                        continue
                    if ev.get('method') == 'Page.frameNavigated':
                        frame = ev.get('params', {}).get('frame', {})
                        path = urlsplit(frame.get('url', '')).path
                        if not frame.get('parentId') and path.startswith('/web/user'):
                            raise BossResponseError('login_required')
                    response = ev.get('params', {}).get('response', {})
                    if ev.get('method') == 'Network.responseReceived' and response.get('status') in (401,403,429):
                        raise BossResponseError('access_restriction_stop')
                return super()._next_completed()
        capture = RestrictedCapture(cdp, sid)
        capture.enable()
        cdp.send('Page.enable', {}, sid)
        url = reader.build_search_url(keyword, city_code, page, {})
        navigation = cdp.send('Page.navigate', {'url': url}, sid) or {}
        if navigation.get('error') or navigation.get('result', {}).get('errorText'):
            raise BossResponseError('page_navigation_failed')
        payload = capture.wait_next_response(timeout=25)
        if stop.is_set():
            return None
        if payload is None:
            raise BossResponseError('list_response_not_captured')
        rows = parse_joblist(payload)
        login = reader.classify_login_probe_response(payload)
        if login.status is not reader.LoginProbeStatus.AVAILABLE:
            raise BossResponseError('login_or_access_restriction_stop')
        if not rows:
            raise BossResponseError('empty_page')
        consumed = capture._consumed
        requests = [ev['params']['request'] for ev in cdp.events
            if ev.get('method') == 'Network.requestWillBeSent'
            and ev.get('sessionId') == sid
            and ev.get('params', {}).get('requestId') in consumed]
        if len(requests) != 1:
            raise BossResponseError('request_page_unconfirmed')
        if confirmed_request_page(requests[0]) != page:
            raise BossResponseError('pagination_metadata_mismatch')
        return payload, time.perf_counter() - started
    except Exception:
        stop.set()
        raise
    finally:
        try:
            if target:
                cdp.send('Target.closeTarget', {'targetId': target})
        finally:
            if cdp:
                cdp.close()


def collect_pages(reader, keyword, city_code, max_pages, port, concurrency,
                  on_page, on_failure, fetch=None, interval=12):
    """Small bounded batches; coordinator alone writes page transactions.

    Any worker or persistence failure prevents scheduling the next batch.
    Already-running browser waits finish before the executor closes.
    """
    stop = threading.Event()
    gate = StartGate(interval)
    fetch = fetch or browser_page
    with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='boss-page') as pool:
        for first in range(1, max_pages + 1, concurrency):
            futures = {pool.submit(fetch, reader, keyword, city_code, page, port, stop, gate): page
                for page in range(first, min(max_pages + 1, first + concurrency))}
            failure = None
            for future in as_completed(futures):
                page = futures[future]
                try:
                    result = future.result()
                    if result is None:
                        on_failure(page, 'cancelled_after_stop')
                        continue
                    payload, elapsed = result
                    on_page(page, payload, elapsed)
                except Exception as exc:
                    stop.set()
                    reason = str(exc) if isinstance(exc, BossResponseError) else type(exc).__name__
                    on_failure(page, reason[:100])
                    failure = failure or exc
            if failure:
                raise failure
            if stop.is_set():
                raise BossResponseError('cancelled_after_stop')
