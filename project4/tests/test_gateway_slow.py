"""The actual WebSocket/TCP chain must propagate browser-side backpressure."""
import asyncio
import json
import socket
import time
from uuid import uuid4

from test_gateway import web_rig


async def test_websocket_slow_receiver_does_not_block_healthy_tcp_peer(web_rig):
    import websockets
    from quiz.client import Client
    core, port = web_rig
    core.config.heartbeat_timeout = 15
    core.config.requests_per_second = 1000
    await asyncio.to_thread(core.store.create_user, 'healthybot', '健康玩家', 'test-pass-123')
    healthy = Client(port=core.port)
    await healthy.connect()
    await healthy.login('healthybot', 'test-pass-123')
    state = await healthy.request('CREATE_ROOM', {'name': '网页慢读'})
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
    sock.setblocking(False)
    await asyncio.get_running_loop().sock_connect(sock, ('127.0.0.1', port))
    ws = await websockets.connect(f'ws://127.0.0.1:{port}/ws', sock=sock, max_queue=1)
    async def request(message):
        await ws.send(json.dumps(message))
        while True:
            reply = json.loads(await ws.recv())
            if reply.get('type') == 'PING':
                await ws.send(json.dumps({'version': 1, 'type': 'PONG', 'request_id': uuid4().hex, 'payload': {'nonce': reply['nonce']}}))
            if reply.get('type') == 'RESPONSE':
                assert reply['ok'], reply
                return reply['data']
    try:
        auth = await request({'version': 1, 'type': 'LOGIN', 'request_id': uuid4().hex,
                              'payload': {'username': 'webtester', 'password': 'test-pass-123'}})
        await request({'version': 1, 'type': 'JOIN_ROOM', 'request_id': uuid4().hex,
                       'session_id': auth['session_id'], 'seq': 1, 'payload': {'room_id': state['room']['id']}})
        slow_core = core.by_user[auth['user']['id']].connection
        ws.transport.pause_reading()
        started = time.monotonic()
        sent = 0
        while time.monotonic() - started < 10 and core.is_online(core.by_user[auth['user']['id']]):
            await healthy.request('CHAT', {'text': f'{sent}:' + '网' * 990})
            sent += 1
            await asyncio.sleep(.002)
        assert slow_core.closed, 'slow browser was not isolated within 10 seconds'
        assert slow_core.reason != 'heartbeat_timeout', 'must exercise backpressure before heartbeat cleanup'
        assert (await healthy.request('GET_STATE'))['room']['id'] == state['room']['id']
        assert sum(e.get('event') == 'CHAT' for e in healthy.events) == sent
    finally:
        ws.transport.abort()
        await healthy.close()
