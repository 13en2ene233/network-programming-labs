"""Sequential browser pagination with a bounded collection/import pipeline."""
import queue
import threading
import time
import json
from urllib.parse import urlsplit, parse_qs

from backend.services.boss_adapter import BossResponseError, parse_joblist
from backend.services.boss_concurrent import StartGate, confirmed_request_page


def browser_stream(reader, keyword, city_code, max_pages, port, stop, interval=12, shared_gate=None,
                   start_page=1, previous_ids=None):
    cdp = None
    target = None
    preserve_failed_tab = False
    gate = shared_gate if shared_gate is not None else StartGate(interval)
    try:
        cdp = reader.CDPSession(port)
        class Capture(reader.NetworkJoblistCapture):
            def _next_completed(self):
                for event in cdp.events:
                    if event.get('sessionId') != sid:
                        continue
                    params = event.get('params', {})
                    if event.get('method') == 'Network.responseReceived' and params.get('response', {}).get('status') in (401, 403, 429):
                        raise BossResponseError('access_restriction_stop')
                    if event.get('method') == 'Page.frameNavigated':
                        frame = params.get('frame', {})
                        path = urlsplit(frame.get('url', '')).path
                        if not frame.get('parentId') and path.startswith('/web/user'):
                            raise BossResponseError('login_required')
                # The vendor scanner does not isolate flattened CDP sessions.
                # Only inspect this tab, preserving the original event evidence.
                events = cdp.events
                try:
                    cdp.events = [event for event in events if event.get('sessionId') == sid]
                    return super()._next_completed()
                finally:
                    cdp.events = events

            def _fetch_body(self, request_id):
                body = super()._fetch_body(request_id)
                try:
                    if isinstance(json.loads(body), dict):
                        self.payload_request_id = request_id
                except (ValueError,TypeError):
                    pass
                return body
        seen = set()
        for page in range(1, max_pages + 1):
            # Only one real tab can be foreground; hold the slot through response.
            with gate.foreground_lock:
                if not gate.wait(stop):
                    return
                started = time.perf_counter()
                if page == 1:
                    target, sid = reader.create_page_session(cdp, background=False)
                    capture = Capture(cdp, sid)
                    capture.enable()
                    cdp.send('Page.enable', {}, sid)
                cdp.send('Target.activateTarget', {'targetId': target})
                cdp.send('Page.bringToFront', {}, sid)
                if not cdp.eval_js("document.visibilityState !== 'hidden'", sid):
                    raise BossResponseError('browser_not_visible')
                before = set(capture._consumed)
                capture.payload_request_id = None
                if page == 1:
                    navigation = cdp.send('Page.navigate', {'url': reader.build_search_url(keyword, city_code, 1, {})}, sid) or {}
                    if navigation.get('error') or navigation.get('result', {}).get('errorText'):
                        raise BossResponseError('page_navigation_failed')
                else:
                    # Normal scroll action; no injected fetch or visibility override.
                    # Scrolling to an unchanged bottom position emits no scroll
                    # event. Move up briefly so the next bottom gesture is real.
                    cdp.eval_js('window.scrollBy(0, -Math.min(window.innerHeight, 600)); void 0;', sid)
                    time.sleep(.15)
                    cdp.eval_js('window.scrollTo(0, document.body.scrollHeight); void 0;', sid)
                payload = capture.wait_next_response(timeout=25)
                if stop.is_set():
                    return
                if payload is None:
                    if not cdp.eval_js("document.visibilityState !== 'hidden'", sid):
                        raise BossResponseError('browser_not_visible')
                    raise BossResponseError('list_response_not_captured')
            rows = parse_joblist(payload)
            if reader.classify_login_probe_response(payload).status is not reader.LoginProbeStatus.AVAILABLE:
                raise BossResponseError('login_or_access_restriction_stop')
            consumed = capture._consumed - before
            if capture.payload_request_id is not None:
                consumed = {capture.payload_request_id}
            requests = [event['params']['request'] for event in cdp.events
                if event.get('sessionId') == sid and event.get('method') == 'Network.requestWillBeSent'
                and event.get('params', {}).get('requestId') in consumed]
            if len(requests) != 1:
                raise BossResponseError('request_page_unconfirmed')
            if confirmed_request_page(requests[0]) != page:
                raise BossResponseError('pagination_metadata_mismatch')
            ids = [row['source_job_id'] for row in rows]
            if not ids:
                raise BossResponseError('empty_page')
            if len(ids) != len(set(ids)):
                raise BossResponseError('duplicate_ids_within_page')
            if set(ids).issubset(seen):
                raise BossResponseError('repeated_page_stop')
            seen.update(ids)
            if page < start_page:
                if set(ids) != set((previous_ids or {}).get(page, [])):
                    raise BossResponseError('resume_page_changed')
            else:
                yield page, payload, time.perf_counter() - started
            if payload.get('zpData', {}).get('hasMore') is False:
                return
    except BossResponseError as exc:
        # Leave a real failed page available for manual diagnosis/verification.
        # Do not reload it, retry it, or extract the full page into stored logs.
        preserve_failed_tab = str(exc) in {
            'list_response_not_captured', 'login_required',
            'browser_not_visible',
            'login_or_access_restriction_stop', 'access_restriction_stop'}
        raise
    finally:
        if cdp:
            try:
                if target and not preserve_failed_tab:
                    cdp.send('Target.closeTarget', {'targetId': target})
            finally:
                cdp.close()


def collect_scroll_pages(reader, keyword, city_code, max_pages, port, concurrency,
                         on_page, on_failure, stream=None, interval=12):
    """Two stages at most: browser reading and coordinator DB transactions."""
    stop = threading.Event()
    pending = queue.Queue(maxsize=1)
    stream = stream or browser_stream
    def put(item):
        while not stop.is_set():
            try:
                pending.put(item, timeout=.1)
                return True
            except queue.Full:
                pass
        return False
    def producer():
        next_page = 1
        try:
            for page, payload, elapsed in stream(reader, keyword, city_code, max_pages, port, stop, interval):
                next_page = page + 1
                ack = threading.Event()
                if not put(('page', page, payload, elapsed, ack)):
                    return
                if concurrency == 1:
                    while not ack.wait(.1):
                        if stop.is_set():
                            return
            put(('done',))
        except Exception as exc:
            put(('error', next_page, exc))
    worker = threading.Thread(target=producer, name='boss-scroll', daemon=True)
    worker.start()
    try:
        while True:
            item = pending.get()
            if item[0] == 'done':
                return
            if item[0] == 'error':
                exc = item[2]
                on_failure(item[1], str(exc)[:100] if isinstance(exc, BossResponseError) else type(exc).__name__)
                raise exc
            _, page, payload, elapsed, ack = item
            try:
                on_page(page, payload, elapsed)
            except Exception as exc:
                on_failure(page, str(exc)[:100] if isinstance(exc, BossResponseError) else type(exc).__name__)
                raise
            finally:
                ack.set()
    finally:
        stop.set()
        worker.join()
