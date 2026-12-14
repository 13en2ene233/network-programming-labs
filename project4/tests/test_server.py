import asyncio
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest


def test_server_exists():
    assert importlib.util.find_spec('quiz.server') is not None


@pytest.fixture
async def rig():
    from quiz.config import Config
    from quiz.server import QuizServer
    root = Path('logs/tests') / uuid4().hex
    root.mkdir(parents=True)
    config = Config(port=0, database=root / 'test.sqlite', log_dir=root, heartbeat_interval=.2, heartbeat_timeout=3, resume_seconds=.4)
    server = QuizServer(config)
    await server.start()
    from quiz.client import Client
    clients = []
    async def add(index, admin=False):
        name = f'tester{index}'
        await asyncio.to_thread(server.store.create_user, name, f'玩家{index}', 'test-pass-123', 'admin' if admin else 'player')
        client = Client('127.0.0.1', server.port)
        await client.connect()
        await client.login(name, 'test-pass-123')
        clients.append(client)
        return client
    yield server, add, clients
    for client in clients:
        await client.close()
    await server.stop()


async def test_ten_clients_room_isolation_and_private_message(rig):
    server, add, _ = rig
    clients = [await add(i) for i in range(10)]
    state = await clients[0].request('CREATE_ROOM', {'name': '测试牌桌', 'mode': 'manual'})
    room_id = state['room']['id']
    for c in clients[1:9]:
        await c.request('JOIN_ROOM', {'room_id': room_id})
    for c in clients:
        c.events.clear()
    await clients[0].request('CHAT', {'text': '分房验证'})
    await asyncio.sleep(.03)
    assert sum(e.get('event') == 'CHAT' for e in clients[1].events) == 1
    assert not any(e.get('event') == 'CHAT' for e in clients[9].events)
    await clients[0].request('WHISPER', {'user_id': clients[9].user['id'], 'text': '私信'})
    await asyncio.sleep(.03)
    assert any(e.get('event') == 'WHISPER' for e in clients[9].events)
    assert not any(e.get('event') == 'WHISPER' for e in clients[1].events)
    assert len(server.connections) == 10


async def test_repeated_request_and_old_seq_do_not_repeat_broadcast(rig):
    from quiz.errors import AppError
    server, add, _ = rig
    a, b = await add(1), await add(2)
    state = await a.request('CREATE_ROOM', {'name': '去重验证'})
    await b.request('JOIN_ROOM', {'room_id': state['room']['id']})
    b.events.clear()
    msg = a.make_request('CHAT', {'text': '只发送一次'})
    first = await a.send_request(msg)
    assert await a.send_request(msg) == first
    await asyncio.sleep(.02)
    assert sum(e.get('event') == 'CHAT' for e in b.events) == 1
    bad = {**msg, 'payload': {'text': '冲突内容'}}
    with pytest.raises(AppError) as err:
        await a.send_request(bad)
    assert err.value.code == 'REQUEST_CONFLICT'
    for _ in range(260):
        await a.request('LIST_ROOMS')
        await asyncio.sleep(.035)
    with pytest.raises(AppError) as err:
        await a.send_request(msg)
    assert err.value.code == 'STALE_REQUEST'


async def test_resume_duplicate_login_and_admin_permission(rig):
    from quiz.client import Client
    from quiz.errors import AppError
    server, add, clients = rig
    a = await add(1)
    state = await a.request('CREATE_ROOM', {'name': '恢复验证'})
    token, sid = a.token, a.session_id
    other = Client('127.0.0.1', server.port)
    await other.connect()
    clients.append(other)
    with pytest.raises(AppError) as err:
        await other.login('tester1', 'test-pass-123')
    assert err.value.code == 'SESSION_ACTIVE'
    await a.close()
    await asyncio.sleep(.03)
    restored = await other.resume(token)
    assert restored['session_id'] == sid
    assert restored['state']['room']['id'] == state['room']['id']
    with pytest.raises(AppError) as err:
        await other.request('ADMIN_QUESTIONS')
    assert err.value.code == 'FORBIDDEN'
    admin = await add(2, admin=True)
    questions = await admin.request('ADMIN_QUESTIONS')
    assert len(questions['questions']) == 10 and questions['total'] >= 30


async def test_unknown_type_and_bad_room_are_recoverable(rig):
    from quiz.errors import AppError
    _, add, _ = rig
    c = await add(1)
    for typ, data, code in [('NOT_A_TYPE', {}, 'UNKNOWN_TYPE'), ('JOIN_ROOM', {'room_id': 'missing'}, 'ROOM_NOT_FOUND')]:
        with pytest.raises(AppError) as err:
            await c.request(typ, data)
        assert err.value.code == code
    assert 'rooms' in await c.request('LIST_ROOMS')


async def test_auto_host_explicit_departure_transfers_room_ownership(rig):
    server, add, _ = rig
    a, b, c = await add(1), await add(2), await add(3)
    state = await a.request('CREATE_ROOM', {'name': '房主转移', 'mode': 'auto'})
    for peer in [b, c]:
        await peer.request('JOIN_ROOM', {'room_id': state['room']['id']})
    for peer in [a, b, c]:
        await peer.request('READY', {'ready': True})
    await a.request('LEAVE_ROOM')
    state = await b.request('GET_STATE')
    assert state['room']['host_id'] == b.user['id']


async def test_same_sequence_different_request_is_conflict(rig):
    from quiz.errors import AppError
    _, add, _ = rig
    a = await add(1)
    request = a.make_request('LIST_ROOMS')
    await a.send_request(request)
    replay = {**request, 'request_id': 'changed-request-id'}
    with pytest.raises(AppError) as caught:
        await a.send_request(replay)
    assert caught.value.code == 'REQUEST_CONFLICT'


async def test_long_admin_page_fits_protocol(rig):
    from quiz.protocol import encode_frame
    server, add, _ = rig
    admin = await add(1, admin=True)
    # Store sorts by question UUID, not insertion time. Make every existing
    # question long so the requested page cannot accidentally contain only
    # short built-ins depending on freshly generated UUIDs.
    for question in await asyncio.to_thread(server.store.list_questions):
        await asyncio.to_thread(server.store.save_question, {
            'category': '长题', 'prompt': '题' * 2000,
            'options': ['甲' * 499 + str(k) for k in range(4)],
            'answer_index': 0, 'explanation': '解' * 3000, 'active': True,
        }, question['id'])
    data = await admin.request('ADMIN_QUESTIONS', {'offset': 0, 'limit': 10})
    assert 0 < len(data['questions']) < 10
    assert len(encode_frame({'type': 'RESPONSE', 'data': data})) <= 65540
    assert data['limit'] == len(data['questions'])


async def test_auto_begins_when_last_unready_member_leaves(rig):
    _, add, _ = rig
    a, b, c = await add(1), await add(2), await add(3)
    state = await a.request('CREATE_ROOM', {'name': '准备离开', 'mode': 'auto'})
    for peer in [b, c]:
        await peer.request('JOIN_ROOM', {'room_id': state['room']['id']})
    await a.request('READY', {'ready': True})
    await b.request('READY', {'ready': True})
    await c.request('LEAVE_ROOM')
    state = await a.request('GET_STATE')
    assert state['room']['match']['status'] == 'RUNNING'


async def test_slow_history_query_does_not_block_other_connections(rig):
    import time
    server, add, _ = rig
    a, b = await add(1), await add(2)
    original = server.store.history
    def slow_history(uid):
        time.sleep(.35)
        return original(uid)
    server.store.history = slow_history
    task = asyncio.create_task(a.request('HISTORY'))
    await asyncio.sleep(.05)
    started = time.perf_counter()
    await b.request('LIST_ROOMS')
    elapsed = time.perf_counter() - started
    await task
    assert elapsed < .15


async def test_question_clock_starts_after_database_commit(rig):
    import time
    server, add, _ = rig
    a, b, c = await add(1), await add(2), await add(3)
    server.config.question_seconds = .2
    original = server.store.create_match
    def slow_commit(*args):
        time.sleep(.35)
        return original(*args)
    server.store.create_match = slow_commit
    state = await a.request('CREATE_ROOM', {'name': '开始计时'})
    for peer in [b, c]:
        await peer.request('JOIN_ROOM', {'room_id': state['room']['id']})
    state = await a.request('START')
    assert state['room']['match']['remaining_ms'] > 100


async def test_legal_long_question_state_trims_history_before_frame_limit(rig):
    from quiz.game import QuizMatch
    from quiz.models import Session, Room
    from quiz.protocol import encode_frame
    server, add, _ = rig
    c = await add(1)
    state = await c.request('CREATE_ROOM', {'name': '😀' * 32})
    room = server.rooms[state['room']['id']]
    players = [c.user['id'], 'other']
    questions = [{'id': str(i), 'version': 1, 'category': '课' * 40, 'prompt': '题' * 2000,
                  'options': ['项' * 500 for _ in range(4)], 'answer_index': 0,
                  'explanation': '解' * 3000} for i in range(10)]
    room.match = QuizMatch('budget', 'auto', c.user['id'], players, questions, 0)
    room.match.command('BUZZ', c.user['id'], {'round_id': 'budget:1'}, 1)
    room.match.command('ANSWER', c.user['id'], {'round_id': 'budget:1', 'answer_index': 0}, 2)
    for i in range(19):
        user = {'id': str(i), 'nickname': '😀' * 24}
        room.members[str(i)] = Session(str(i), '', user, None)
    for i in range(29):
        server.rooms[str(i)] = Room(str(i), '😀' * 32, 'manual', '课' * 40, 'x')
    for _ in range(8):
        room.chat.append({'text': '😀' * 1000, 'nickname': '😀' * 24})
    snapshot = server.state(server.by_user[c.user['id']])
    assert len(snapshot['room']['chat']) < 8
    assert len(encode_frame({'type': 'EVENT', 'data': snapshot})) <= 65540
    room.persisted = True
    room.match = None


async def test_resumed_answer_retry_uses_original_result_without_extra_points(rig):
    from quiz.client import Client
    server, add, clients = rig
    a, b = await add(1), await add(2)
    state = await a.request('CREATE_ROOM', {'name': '恢复答案', 'mode': 'auto'})
    await b.request('JOIN_ROOM', {'room_id': state['room']['id']})
    await a.request('READY')
    state = await b.request('READY')
    match = state['room']['match']
    snapshot = await asyncio.to_thread(server.store.match_detail, match['match_id'])
    await a.request('BUZZ', {'round_id': match['round_id']})
    answer_request = a.make_request('ANSWER', {'round_id': match['round_id'], 'answer_index': snapshot['questions'][0]['answer_index']})
    original = await a.send_request(answer_request)
    token = a.token
    await a.close()
    await asyncio.sleep(.03)
    restored = Client(port=server.port)
    await restored.connect()
    clients.append(restored)
    await restored.resume(token)
    repeated = await restored.send_request(answer_request)
    assert repeated == original
    state = await restored.request('GET_STATE')
    assert state['room']['match']['scores'][restored.user['id']] == 10


async def test_real_illegal_frames_close_only_offending_connection(rig):
    import struct
    from quiz.protocol import read_frame
    server, add, _ = rig
    healthy = await add(1)
    for raw in [struct.pack('!I', 0), struct.pack('!I', 65537), struct.pack('!I', 1) + b'{']:
        reader, writer = await asyncio.open_connection('127.0.0.1', server.port)
        writer.write(raw)
        await writer.drain()
        response = await asyncio.wait_for(read_frame(reader), 1)
        assert response['type'] == 'ERROR'
        await asyncio.sleep(.03)
        writer.close()
        await writer.wait_closed()
        assert 'rooms' in await healthy.request('LIST_ROOMS')


async def test_expired_recovery_token_cannot_rejoin_old_session(rig):
    from quiz.client import Client
    from quiz.errors import AppError
    server, add, clients = rig
    a = await add(1)
    token = a.token
    await a.close()
    await asyncio.sleep(.55)
    peer = Client(port=server.port)
    clients.append(peer)
    await peer.connect()
    with pytest.raises(AppError) as err:
        await peer.resume(token)
    assert err.value.code == 'INVALID_SESSION'
    assert not server.by_user.get(a.user['id'])
