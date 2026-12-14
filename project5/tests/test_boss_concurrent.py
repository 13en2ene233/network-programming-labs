import threading
import time
from types import SimpleNamespace
import pytest
from backend.services.boss_adapter import BossResponseError
from backend.services.boss_concurrent import collect_pages, browser_page


@pytest.mark.parametrize('http_request,expected', [
    ({'url':'https://www.zhipin.com/list?page=2'}, 2),
    ({'url':'https://www.zhipin.com/list?_=123','method':'POST','postData':'page=2&pageSize=15&query=test'}, 2),
    ({'url':'https://www.zhipin.com/list','method':'POST','postData':'{"page":2}'}, 2),
])
def test_page_from_browser_query_or_post(http_request, expected):
    from backend.services.boss_concurrent import confirmed_request_page
    assert confirmed_request_page(http_request) == expected


@pytest.mark.parametrize('http_request', [
    {'url':'https://www.zhipin.com/list'},
    {'url':'https://www.zhipin.com/list?page=1','method':'POST','postData':'page=2'},
    {'url':'https://www.zhipin.com/list','method':'POST','postData':'page=1&page=2'},
])
def test_missing_or_conflicting_page_stops(http_request):
    from backend.services.boss_concurrent import confirmed_request_page
    with pytest.raises(BossResponseError, match='request_page_unconfirmed'):
        confirmed_request_page(http_request)


def test_two_workers_overlap_but_writes_are_coordinated():
    lock = threading.Lock()
    active = peak = 0
    barrier = threading.Barrier(2)
    saved = []
    owner = threading.get_ident()
    def fetch(reader, keyword, city, page, port, stop, gate):
        nonlocal active, peak
        assert gate.wait(stop)
        with lock:
            active += 1
            peak = max(peak, active)
        barrier.wait(timeout=2)
        with lock:
            active -= 1
        return {'page': page}, .01
    def save(page, payload, elapsed):
        assert threading.get_ident() == owner
        saved.append(page)
    collect_pages(None, 'Python', 'city', 4, 9222, 2, save,
        lambda *args: pytest.fail('unexpected failure'), fetch=fetch, interval=0)
    assert peak == 2
    assert sorted(saved) == [1,2,3,4]


def test_failure_stops_next_batch_and_preserves_committed_page():
    saved, errors, started = [], [], []
    done = threading.Event()
    def fetch(reader, keyword, city, page, port, stop, gate):
        started.append(page)
        if page == 2:
            assert done.wait(2)
            raise BossResponseError('access_restriction_stop')
        return {}, .01
    def save(page, payload, elapsed):
        saved.append(page)
        done.set()
    with pytest.raises(BossResponseError, match='access_restriction_stop'):
        collect_pages(None, 'Python', 'city', 10, 9222, 2, save,
            lambda page, reason: errors.append((page,reason)), fetch=fetch, interval=0)
    assert saved == [1]
    assert sorted(started) == [1,2]
    assert errors == [(2,'access_restriction_stop')]


def test_start_gate_enforces_spacing():
    starts = []
    def fetch(reader, keyword, city, page, port, stop, gate):
        assert gate.wait(stop)
        starts.append(time.monotonic())
        time.sleep(.06)
        return {}, .06
    collect_pages(None, 'Python', 'city', 2, 9222, 2, lambda *args: None,
        lambda *args: None, fetch=fetch, interval=.03)
    assert starts[1]-starts[0] >= .025


@pytest.mark.parametrize('actual_page,status,error', [('1',200,'pagination_metadata_mismatch'),('2',429,'access_restriction_stop'),('2',200,'list_response_not_captured'),('2',200,'login_required'),('2',200,'page_navigation_failed'),('2',200,None)])
def test_browser_page_checks_actual_page_and_restriction(actual_page,status,error):
    closed = []
    class CDP:
        def __init__(self,port):
            self.events=[{'sessionId':'sid','method':'Network.requestWillBeSent','params':{'requestId':'r','request':{'url':f'https://www.zhipin.com/wapi/zpgeek/search/joblist.json?page={actual_page}'}}},
                {'sessionId':'sid','method':'Network.responseReceived','params':{'response':{'status':status}}}]
        def send(self,*args):
            if args[0]=='Page.navigate' and error=='page_navigation_failed':
                return {'result':{'errorText':'net::ERR_CONNECTION_RESET'}}
            if args[0]=='Target.closeTarget': closed.append('target')
        def close(self): closed.append('connection')
    class Capture:
        def __init__(self,cdp,sid):
            self._consumed={'r'}
            if error=='login_required':
                cdp.events.append({'sessionId':sid,'method':'Page.frameNavigated','params':{'frame':{'url':'https://www.zhipin.com/web/user/'}}})
        def enable(self): pass
        def _next_completed(self): return 'r'
        def wait_next_response(self,timeout):
            self._next_completed()
            if error == 'list_response_not_captured':
                return None
            return {'code':0,'zpData':{'jobList':[{'encryptJobId':'abc12345','jobName':'Python'}]}}
    available=object()
    reader=SimpleNamespace(CDPSession=CDP,NetworkJoblistCapture=Capture,
        create_page_session=lambda cdp,background:('target','sid'),
        build_search_url=lambda *args:'https://www.zhipin.com/web/geek/job?page=2',
        LoginProbeStatus=SimpleNamespace(AVAILABLE=available),
        classify_login_probe_response=lambda data:SimpleNamespace(status=available))
    from backend.services.boss_concurrent import StartGate
    stop=threading.Event()
    if error:
        with pytest.raises(BossResponseError,match=error):
            browser_page(reader,'Python','city',2,9222,stop,StartGate(0))
        assert stop.is_set()
    else:
        assert browser_page(reader,'Python','city',2,9222,stop,StartGate(0))[0]['code']==0
    assert closed==['target','connection']

