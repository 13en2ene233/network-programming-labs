"""Reusable actual TCP client for bots, CLI and acceptance tests."""
import asyncio
import contextlib
from collections import deque
from uuid import uuid4

from .errors import AppError
from .protocol import encode_frame, read_frame


class Client:
    def __init__(self, host='127.0.0.1', port=9104, on_event=None):
        self.host, self.port = host, port
        self.session_id = self.token = self.user = None
        self.seq = 0
        self.events = deque(maxlen=5000)
        self.pending = {}
        self.on_event = on_event
        self.reader = self.writer = self.task = None
        self.write_lock = asyncio.Lock()

    async def connect(self):
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        self.task = asyncio.create_task(self._read())

    async def _write(self, message):
        async with self.write_lock:
            self.writer.write(encode_frame(message))
            await self.writer.drain()

    async def _read(self):
        try:
            while True:
                message = await read_frame(self.reader)
                if message.get('type') == 'PING':
                    await self._write({'version': 1, 'type': 'PONG', 'request_id': uuid4().hex,
                                       'payload': {'nonce': message['nonce']}})
                elif message.get('type') == 'RESPONSE':
                    future = self.pending.get(message.get('request_id'))
                    if future and not future.done():
                        future.set_result(message)
                else:
                    self.events.append(message)
                    if self.on_event:
                        self.on_event(message)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, AppError) as exc:
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError(str(exc)))

    def make_request(self, kind, payload=None):
        message = {'version': 1, 'type': kind, 'request_id': uuid4().hex, 'payload': payload or {}}
        if kind not in {'REGISTER', 'LOGIN', 'RESUME', 'PONG'}:
            self.seq += 1
            message.update(session_id=self.session_id, seq=self.seq)
        return message

    async def send_request(self, message, timeout=10):
        rid = message['request_id']
        future = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        try:
            await self._write(message)
            response = await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(rid, None)
        if not response['ok']:
            raise AppError(response['error']['code'], response['error']['message'])
        return response['data']

    async def request(self, kind, payload=None, timeout=10):
        return await self.send_request(self.make_request(kind, payload), timeout)

    def _authenticated(self, data):
        self.user, self.token, self.session_id = data['user'], data['token'], data['session_id']
        self.seq = data['next_seq'] - 1
        return data

    async def login(self, username, password):
        return self._authenticated(await self.request('LOGIN', {'username': username, 'password': password}))

    async def resume(self, token):
        return self._authenticated(await self.request('RESUME', {'token': token}))

    async def close(self):
        if self.writer:
            self.writer.close()
            with contextlib.suppress(ConnectionError, OSError):
                await self.writer.wait_closed()
        if self.task:
            self.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, ConnectionError, OSError):
                await self.task
