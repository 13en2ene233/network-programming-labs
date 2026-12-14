import threading
from types import SimpleNamespace
import pytest
from backend.services.boss_adapter import BossResponseError
from backend.services.boss_scroll import browser_stream, collect_scroll_pages


def test_pipeline_reads_next_page_while_coordinator_imports():
    reading_next = threading.Event()
    owner = threading.get_ident()
    saved = []
    def stream(*args):
        yield 1, {}, .1
        reading_next.set()
        yield 2, {}, .1
    def save(page, payload, elapsed):
        assert threading.get_ident() == owner
        if page == 1:
            assert reading_next.wait(2)
        saved.append(page)
    collect_scroll_pages(None, '', '', 2, 9222, 2, save,
        lambda *args: pytest.fail('unexpected failure'), stream=stream)
    assert saved == [1, 2]


def test_network_failure_keeps_imported_page():
    saved, failures = [], []
    def stream(*args):
        yield 1, {}, .1
        raise BossResponseError('access_restriction_stop')
    with pytest.raises(BossResponseError, match='access_restriction_stop'):
        collect_scroll_pages(None, '', '', 4, 9222, 2,
            lambda page, *args: saved.append(page),
            lambda page, reason: failures.append((page, reason)), stream=stream)
    assert saved == [1]
    assert failures == [(2, 'access_restriction_stop')]


@pytest.mark.parametrize('wrong_page', [False, True, 'timeout', 'skipped_body', 'hidden'])
def test_scroll_uses_one_navigation_checks_page_and_stops_at_end(wrong_page):
    actions = []
    available = object()
    class CDP:
        def __init__(self, port):
            self.events = []
            self.page = 1
        def send(self, method, *args):
            actions.append(method)
            return {}
        def eval_js(self, expression, sid):
            if 'document.visibilityState' in expression:
                return wrong_page != 'hidden'
            if 'scrollBy' in expression:
                actions.append('scroll-up')
                return
            assert 'scrollTo' in expression
            self.page += 1
            actions.append('scroll')
        def close(self): actions.append('close')
    class Capture:
        def __init__(self, cdp, sid):
            self.cdp, self.sid, self._consumed = cdp, sid, set()
        def enable(self): pass
        def _next_completed(self):
            assert all(e.get('sessionId')==self.sid for e in self.cdp.events)
            return None
        def wait_next_response(self, timeout):
            self._next_completed()
            if wrong_page == 'timeout':
                return None
            page = self.cdp.page
            request = str(page)
            self._consumed.add(request)
            if wrong_page=='skipped_body':
                self._consumed.add('unreadable-body')
                self.payload_request_id=request
                self.cdp.events.append({'sessionId':self.sid,'method':'Network.requestWillBeSent',
                    'params':{'requestId':'unreadable-body','request':{'url':'https://www.zhipin.com/wapi/zpgeek/pc/recommend/job/list.json?page=999'}}})
            self.cdp.events.append({'sessionId':self.sid, 'method':'Network.requestWillBeSent',
                'params':{'requestId':request,'request':{'url':f'https://www.zhipin.com/wapi/zpgeek/pc/recommend/job/list.json?page={1 if wrong_page is True else page}'}}})
            self.cdp.events.append({'sessionId':'another-tab','method':'Network.loadingFinished','params':{'requestId':'other'}})
            return {'code':0,'zpData':{'jobList':[{'encryptJobId':f'job000{page}', 'jobName':'测试岗位'}], 'hasMore':page < 2}}
    reader = SimpleNamespace(CDPSession=CDP, NetworkJoblistCapture=Capture,
        create_page_session=lambda cdp, background: ('target', 'sid'),
        build_search_url=lambda *args: 'https://www.zhipin.com/web/geek/jobs?page=1',
        LoginProbeStatus=SimpleNamespace(AVAILABLE=available),
        classify_login_probe_response=lambda payload: SimpleNamespace(status=available))
    gen = browser_stream(reader, '', '', 10, 9222, threading.Event(), interval=0)
    if wrong_page == 'hidden':
        with pytest.raises(BossResponseError, match='browser_not_visible'):
            next(gen)
        assert 'Page.navigate' not in actions
        assert 'Target.closeTarget' not in actions
        return
    if wrong_page == 'timeout':
        with pytest.raises(BossResponseError, match='list_response_not_captured'):
            next(gen)
        assert actions[-1] == 'close'
        assert 'Target.closeTarget' not in actions
        return
    if wrong_page is True:
        assert next(gen)[0] == 1
        with pytest.raises(BossResponseError, match='pagination_metadata_mismatch'):
            next(gen)
    else:
        assert [page for page, _, _ in gen] == [1, 2]
    assert actions.count('Page.navigate') == 1
    assert actions.count('scroll') == 1
    assert actions.count('scroll-up') == 1
    assert actions.index('scroll-up') < actions.index('scroll')
    assert actions.count('Target.activateTarget') == 2
    assert actions.count('Page.bringToFront') == 2
    assert actions[-2:] == ['Target.closeTarget', 'close']
