import asyncio
import html
import json
import time
from contextlib import nullcontext

import httpx

from tests.test_mohrss_stage2 import collector


def response(page, count=20):
    fields = {
        'pageNo': str(page), 'totalpages': '500', 'totalcount': '10000',
        'findjoblist': json.dumps([
            {'acb200': str(page * 100 + index), 'aca112': '岗位', 'aab004': '企业'}
            for index in range(count)
        ]),
    }
    body = ''.join(f'<input id="{key}" value="{html.escape(value)}">' for key, value in fields.items())
    return httpx.Response(200, text=body)


def setup_run(collector, monkeypatch, tmp_path):
    from backend.models import CollectionRun
    from backend.services import mohrss_unique_collector as module

    _, factory = collector
    monkeypatch.setattr(module, 'Session', factory)
    monkeypatch.setattr(module, 'exclusive_work', nullcontext)
    monkeypatch.setattr(module, 'RAW_DIR', tmp_path / 'raw')
    with factory.begin() as db:
        db.add(CollectionRun(id='concurrent', source_id=1, status='paused',
            config={'mode': 'mohrss_unique_campaign', 'unique_target': 10000,
                    'max_new_pages': 10, 'observed_total_pages': 500}))
    return module, factory


def test_bounded_concurrent_requests_are_distinct_and_resumable(collector, monkeypatch, tmp_path):
    from sqlalchemy import select, func
    from backend.models import RawRequest, RawRecord

    module, factory = setup_run(collector, monkeypatch, tmp_path)
    active = peak = 0
    calls = []

    async def handler(request):
        nonlocal active, peak
        page = int(request.url.params['pageNo'])
        calls.append(page)
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return response(page)

    transport = httpx.MockTransport(handler)
    result = module.collect_segment('concurrent', stop_after=5, transport=transport,
                                    concurrency=5, interval=0)
    assert result['collected_pages'] == 5
    assert 1 < peak <= 5
    assert sorted(calls) == [1, 2, 3, 4, 5]
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(RawRequest)) == 5
        assert db.scalar(select(func.count()).select_from(RawRecord)) == 100

    module.collect_segment('concurrent', stop_after=5, transport=transport,
                           concurrency=5, interval=0)
    assert sorted(calls) == list(range(1, 11))


def test_restriction_stops_following_batches_and_records_every_started_page(collector, monkeypatch, tmp_path):
    from sqlalchemy import select
    from backend.models import RawRequest

    module, factory = setup_run(collector, monkeypatch, tmp_path)
    calls = []

    async def handler(request):
        page = int(request.url.params['pageNo'])
        calls.append(page)
        if page == 2:
            return httpx.Response(429, text='Too Many Requests')
        await asyncio.sleep(0.05)
        return response(page)

    result = module.collect_segment('concurrent', stop_after=10,
                                    transport=httpx.MockTransport(handler),
                                    concurrency=5, interval=0)
    assert result['reason'] == 'access_restriction_stop'
    assert max(calls) <= 5
    with factory() as db:
        requests = list(db.scalars(select(RawRequest).order_by(RawRequest.page)))
        assert sorted(item.page for item in requests) == sorted(calls)
        assert any(item.page == 2 and not item.success for item in requests)
        assert all(item.success or item.failure_reason for item in requests)


def test_global_start_interval_spans_batches(collector, monkeypatch, tmp_path):
    module, _ = setup_run(collector, monkeypatch, tmp_path)
    starts = []

    async def handler(request):
        starts.append(time.monotonic())
        return response(int(request.url.params['pageNo']))

    module.collect_segment('concurrent', stop_after=6,
        transport=httpx.MockTransport(handler), concurrency=5, interval=0.06)
    assert len(starts) == 6
    gaps=[b-a for a,b in zip(starts,starts[1:])]
    assert all(gap >= 0.035 for gap in gaps),gaps


def test_ordinary_error_keeps_success_and_retries_unfinished_page(collector, monkeypatch, tmp_path):
    from sqlalchemy import select
    from backend.models import CollectionRun, RawRequest

    module, factory = setup_run(collector, monkeypatch, tmp_path)
    calls = []

    async def broken(request):
        page = int(request.url.params['pageNo'])
        calls.append(page)
        if page == 2:raise httpx.RemoteProtocolError('connection closed')
        if page > 2:await asyncio.sleep(0.05)
        return response(page)

    result = module.collect_segment('concurrent', stop_after=5,
        transport=httpx.MockTransport(broken), concurrency=5, interval=0)
    assert result['reason'] == 'RemoteProtocolError'
    with factory.begin() as db:
        run = db.get(CollectionRun,'concurrent')
        assert run.config['next_page'] == 2
        assert db.scalar(select(RawRequest.success).where(
            RawRequest.collection_run_id=='concurrent',RawRequest.page==1)) is True
        run.config={**run.config,'blocked':False}

    resumed = []
    def healthy(request):
        page=int(request.url.params['pageNo']);resumed.append(page)
        return response(page)
    module.collect_segment('concurrent', stop_after=2,
        transport=httpx.MockTransport(healthy))
    assert resumed == [2,3]


def test_pause_prevents_new_starts_and_keeps_completed_evidence(collector, monkeypatch, tmp_path):
    from sqlalchemy import select,func
    from backend.models import CollectionRun,RawRequest

    module,factory=setup_run(collector,monkeypatch,tmp_path)
    calls=[]

    async def handler(request):
        page=int(request.url.params['pageNo']);calls.append(page)
        if page==1:
            with factory.begin() as db:
                run=db.get(CollectionRun,'concurrent')
                run.config={**run.config,'pause_requested':True}
        return response(page)

    result=module.collect_segment('concurrent',stop_after=5,
        transport=httpx.MockTransport(handler),concurrency=5,interval=0.06)
    assert result['reason'] is None and result['pause_reason']=='operator_paused'
    assert calls==[1]
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(RawRequest))==1


def test_repeated_page_in_batch_is_not_admitted(collector, monkeypatch, tmp_path):
    from sqlalchemy import select,func
    from backend.models import CollectionRun,RawRequest,RawRecord

    module,factory=setup_run(collector,monkeypatch,tmp_path)
    calls=[]

    async def handler(request):
        page=int(request.url.params['pageNo']);calls.append(page)
        return response(page if page==1 else 1)

    result=module.collect_segment('concurrent',stop_after=5,
        transport=httpx.MockTransport(handler),concurrency=5,interval=0)
    assert result['reason'] in ('pagination_metadata_mismatch','repeated_page_stop')
    assert max(calls)<=5
    with factory() as db:
        run=db.get(CollectionRun,'concurrent')
        assert run.config['next_page']==2 and run.config['blocked']
        assert db.scalar(select(func.count()).select_from(RawRecord))==20
        assert db.scalar(select(func.count()).select_from(RawRequest).where(RawRequest.success==True))==1
