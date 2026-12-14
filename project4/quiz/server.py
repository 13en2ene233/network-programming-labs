"""Authoritative TCP core. No game or account decisions live in the gateway."""
import asyncio
import contextlib
import hashlib
import json
import secrets
import time
from uuid import uuid4

from .commands import Commands
from .config import Config
from .errors import AppError
from .events import EventLog
from .models import Session
from .protocol import validate_request
from .store import Store
from .transport import Connection


class QuizServer(Commands):
    def __init__(self, config=None):
        self.config = config or Config()
        self.connections, self.sessions, self.by_user, self.tokens, self.rooms = {}, {}, {}, {}, {}
        self.categories = []
        self.state_lock = asyncio.Lock()
        self.auth_slots = asyncio.Semaphore(2)
        self.auth_waiting = 0
        self.tasks = set()
        self.store = self.log = self.listener = self.ticker = None
        self.stopping = False

    async def start(self):
        self.store = await asyncio.to_thread(Store, self.config.database)
        interrupted = await asyncio.to_thread(self.store.mark_interrupted)
        self.categories = await asyncio.to_thread(self.store.categories)
        self.log = EventLog(self.config.log_dir)
        self.listener = await asyncio.start_server(self.accept, self.config.host, self.config.port)
        self.port = self.listener.sockets[0].getsockname()[1]
        self.ticker = asyncio.create_task(self.maintenance())
        self.log.emit('server_started', port=self.port, interrupted_matches=interrupted)

    async def accept(self, reader, writer):
        if len(self.connections) >= self.config.max_connections:
            writer.close()
            return
        connection = Connection(self, reader, writer)
        self.connections[connection.id] = connection
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            await connection.run()
        finally:
            self.tasks.discard(task)

    async def auth(self, connection, kind, payload):
        if connection.session:
            raise AppError('ALREADY_LOGGED_IN', '当前连接已经登录')
        if kind == 'RESUME':
            token = payload.get('token')
            if not isinstance(token, str):
                raise AppError('INVALID_SESSION', '恢复凭据无效')
            async with self.state_lock:
                session = self.tokens.get(token)
                if not session or session.offline_at is None and not self.is_online(session):
                    raise AppError('INVALID_SESSION', '会话已失效，请重新登录')
                if self.is_online(session):
                    raise AppError('SESSION_ACTIVE', '账号已在其他连接中在线')
                if time.monotonic() - session.offline_at >= self.config.resume_seconds:
                    await self.expire(session)
                    raise AppError('INVALID_SESSION', '恢复窗口已结束，请重新登录')
                session.connection, session.offline_at = connection, None
                connection.session = session
                if session.room_id in self.rooms:
                    self.publish(self.rooms[session.room_id])
                self.lobby()
                self.log.emit('session_resumed', connection_id=connection.id, session_id=session.id)
                return self.auth_data(session)
        if self.auth_waiting >= 16:
            raise AppError('AUTH_BUSY', '登录请求较多，请稍后重试')
        self.auth_waiting += 1
        try:
            async with self.auth_slots:
                if kind == 'REGISTER':
                    user = await asyncio.to_thread(self.store.create_user, payload.get('username'), payload.get('nickname'), payload.get('password'))
                    return {'user': user}
                user = await asyncio.to_thread(self.store.authenticate, payload.get('username'), payload.get('password'))
        finally:
            self.auth_waiting -= 1
        async with self.state_lock:
            old = self.by_user.get(user['id'])
            if old:
                if self.is_online(old):
                    raise AppError('SESSION_ACTIVE', '账号已在其他连接中在线')
                await self.expire(old)
            if connection.closed:
                raise AppError('CONNECTION_CLOSED', '连接已经关闭')
            session = Session(uuid4().hex, secrets.token_urlsafe(32), user, connection)
            self.sessions[session.id] = session
            self.by_user[user['id']] = session
            self.tokens[session.token] = session
            connection.session = session
            self.lobby()
            self.log.emit('session_login', connection_id=connection.id, session_id=session.id, user_id=user['id'])
            return self.auth_data(session)

    def auth_data(self, session):
        return {'user': session.user, 'session_id': session.id, 'token': session.token,
                'next_seq': session.max_seq + 1, 'state': self.state(session)}

    @staticmethod
    def error(rid, exc):
        return {'type': 'RESPONSE', 'request_id': rid, 'ok': False,
                'error': {'code': exc.code, 'message': exc.message}}

    async def handle(self, connection, message):
        rid = message.get('request_id') if isinstance(message.get('request_id'), str) else None
        kind = message.get('type')
        response = None
        try:
            validate_request(message)
            payload = message.get('payload', {})
            if kind == 'PONG':
                if connection.nonce and secrets.compare_digest(str(payload.get('nonce', '')), connection.nonce):
                    connection.last_pong = time.monotonic()
                    connection.nonce = None
                return
            now = time.monotonic()
            while connection.rates and connection.rates[0] <= now - 1:
                connection.rates.popleft()
            if len(connection.rates) >= self.config.requests_per_second:
                raise AppError('RATE_LIMIT', '发送太快，请稍后再试')
            connection.rates.append(now)
            if kind in {'REGISTER', 'LOGIN', 'RESUME'}:
                data = await self.auth(connection, kind, payload)
                response = {'type': 'RESPONSE', 'request_id': rid, 'ok': True, 'data': data}
            else:
                async with self.state_lock:
                    session = connection.session
                    if not session or self.sessions.get(session.id) is not session:
                        raise AppError('AUTH_REQUIRED', '请先登录')
                    if session.connection is not connection or message.get('session_id') != session.id:
                        raise AppError('INVALID_SESSION', '当前会话凭据无效')
                    seq = message.get('seq')
                    if type(seq) is not int or not 1 <= seq <= 2**53 - 1:
                        raise AppError('INVALID_SEQUENCE', '请求序号无效')
                    digest = hashlib.sha256(json.dumps([kind, payload], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
                    cached = session.cache.get(rid)
                    if cached:
                        if cached[0] != seq or cached[1] != digest:
                            raise AppError('REQUEST_CONFLICT', '同一请求编号不能用于不同内容')
                        response = cached[2]
                    elif seq <= session.max_seq:
                        if any(entry[0] == seq for entry in session.cache.values()):
                            raise AppError('REQUEST_CONFLICT', '同一序号不能用于不同请求')
                        raise AppError('STALE_REQUEST', '旧请求已过期，请查询当前状态')
                    else:
                        session.max_seq = seq
                if response is None:
                    try:
                        if kind in {'HISTORY', 'MATCH_DETAIL', 'ADMIN_QUESTIONS', 'ADMIN_REPORTS'}:
                            # Read-only work does not hold the global room-state lock.
                            data = await self.dispatch(session, kind, payload)
                        else:
                            async with self.state_lock:
                                data = await self.dispatch(session, kind, payload)
                        response = {'type': 'RESPONSE', 'request_id': rid, 'ok': True, 'data': data}
                    except AppError as exc:
                        response = self.error(rid, exc)
                    size = len(json.dumps(response, ensure_ascii=False).encode())
                    session.cache[rid] = (seq, digest, response, size)
                    session.cache_bytes += size
                    # Bound cached response memory as well as entry count.
                    while len(session.cache) > 256 or session.cache_bytes > 1024 * 1024:
                        _, expired = session.cache.popitem(last=False)
                        session.cache_bytes -= expired[3]

        except AppError as exc:
            response = self.error(rid, exc)
        except Exception as exc:
            self.log.emit('request_internal_error', connection_id=connection.id, request_id=rid, kind=kind,
                          error_type=type(exc).__name__)
            response = self.error(rid, AppError('INTERNAL_ERROR', '操作未完成，请查询当前状态后重试'))
        if response:
            connection.send(response)
            self.log.emit('request', connection_id=connection.id, request_id=rid, kind=kind,
                          session_id=connection.session.id if connection.session else None,
                          ok=response['ok'], error=None if response['ok'] else response['error']['code'])
        if kind == 'LOGOUT' and response and response['ok']:
            await asyncio.sleep(.015)
            connection.close('logout')

    async def expire(self, session):
        await self.leave(session)
        self.sessions.pop(session.id, None)
        self.tokens.pop(session.token, None)
        if self.by_user.get(session.user['id']) is session:
            self.by_user.pop(session.user['id'], None)

    async def detached(self, connection):
        self.connections.pop(connection.id, None)
        if self.stopping:
            return
        async with self.state_lock:
            session = connection.session
            if session and self.sessions.get(session.id) is session and session.connection is connection:
                session.connection, session.offline_at = None, time.monotonic()
                room = self.rooms.get(session.room_id)
                if room:
                    room.ready.discard(session.user['id'])
                    self.publish(room)
                    await self.maybe_auto(room)
                self.lobby()

    async def maintenance(self):
        while True:
            await asyncio.sleep(.05)
            now = time.monotonic()
            for c in list(self.connections.values()):
                if not c.session and now - c.created > self.config.login_timeout:
                    c.close('login_timeout')
                elif c.session and now - c.last_pong > self.config.heartbeat_timeout:
                    c.close('heartbeat_timeout')
                elif now - c.last_ping >= self.config.heartbeat_interval and not c.nonce:
                    c.last_ping = now
                    c.nonce = secrets.token_hex(8)
                    c.send({'type': 'PING', 'nonce': c.nonce})
            async with self.state_lock:
                for s in list(self.sessions.values()):
                    if s.offline_at is not None and now - s.offline_at >= self.config.resume_seconds:
                        await self.expire(s)
                for room in list(self.rooms.values()):
                    if room.match and room.match.status == 'RUNNING':
                        host = room.members.get(room.host_id)
                        offline_at = host.offline_at if host else now - 61
                        changed = room.match.tick(now, {uid for uid, s in room.members.items() if self.is_online(s)}, offline_at)
                        if changed:
                            await self.settled(room)
                            self.publish(room)

    async def stop(self):
        self.stopping = True
        if self.listener:
            self.listener.close()
            await self.listener.wait_closed()
        if self.ticker:
            self.ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.ticker
        for c in list(self.connections.values()):
            c.close('server_shutdown')
        if self.tasks:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)
        if self.store:
            for room in self.rooms.values():
                if room.match and room.match.status == 'RUNNING':
                    room.match.interrupt('server_shutdown')
                    await asyncio.to_thread(self.store.finish_match, room.match.match_id, room.match.result())
            await asyncio.to_thread(self.store.close)
        if self.log:
            self.log.emit('server_stopped', dropped_log_records=self.log.dropped)
            await asyncio.to_thread(self.log.close)


async def main(config):
    server = QuizServer(config)
    await server.start()
    print(f'TCP ready: {config.host}:{server.port}', flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await server.stop()


if __name__ == '__main__':
    import argparse
    from pathlib import Path
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=9104)
    parser.add_argument('--database', type=Path, default=Config.database)
    args = parser.parse_args()
    try:
        asyncio.run(main(Config(port=args.port, database=args.database)))
    except KeyboardInterrupt:
        pass
