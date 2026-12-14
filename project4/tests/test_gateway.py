import asyncio
import importlib.util
import json
import socket
from pathlib import Path
from uuid import uuid4

import pytest


def test_gateway_exists():
    assert importlib.util.find_spec('quiz.gateway') is not None


@pytest.fixture
async def web_rig():
    import uvicorn
    from quiz.config import Config
    from quiz.server import QuizServer
    from quiz.gateway import create_app
    root = Path('logs/tests') / uuid4().hex
    root.mkdir(parents=True)
    core = QuizServer(Config(port=0, database=root/'db.sqlite', log_dir=root,
                             heartbeat_interval=.1, heartbeat_timeout=.45, login_timeout=3))
    await core.start()
    await asyncio.to_thread(core.store.create_user, 'webtester', '网页玩家', 'test-pass-123')
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    web_port = sock.getsockname()[1]
    app = create_app(tcp_port=core.port)
    uv = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off', ws_max_size=65536, ws_max_queue=8, ws_per_message_deflate=False))
    task = asyncio.create_task(uv.serve(sockets=[sock]))
    while not uv.started:
        await asyncio.sleep(.01)
    yield core, web_port
    uv.should_exit = True
    await task
    await core.stop()


async def test_gateway_real_tcp_login_and_browser_heartbeat_cleanup(web_rig):
    import websockets
    core, port = web_rig
    async with websockets.connect(f'ws://127.0.0.1:{port}/ws') as ws:
        await ws.send(json.dumps({'version':1, 'type':'LOGIN','request_id':'login','payload':{'username':'webtester','password':'test-pass-123'}}))
        while True:
            message = json.loads(await ws.recv())
            if message.get('type') == 'RESPONSE':
                assert message['ok']
                break
        assert len(core.connections) == 1
        # Intentionally no browser PONG: the gateway must not answer for us.
        await asyncio.sleep(.65)
        assert not core.connections
        assert next(iter(core.sessions.values())).offline_at is not None


async def test_gateway_rejects_cross_origin(web_rig):
    import websockets
    _, port = web_rig
    with pytest.raises(websockets.exceptions.InvalidStatus):
        async with websockets.connect(f'ws://127.0.0.1:{port}/ws', origin='http://untrusted.example'):
            pass
