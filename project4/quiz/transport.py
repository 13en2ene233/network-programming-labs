import asyncio
import contextlib
import socket
import time
from collections import deque
from uuid import uuid4

from .errors import AppError
from .protocol import encode_frame, read_frame


class Connection:
    """Each connection owns its send queue; broadcasts never drain a peer."""
    def __init__(self, server, reader, writer):
        self.server, self.reader, self.writer = server, reader, writer
        self.id = uuid4().hex
        self.session = None
        self.queue = asyncio.Queue(maxsize=server.config.queue_frames)
        self.pending_bytes = 0
        self.peak_bytes = 0
        self.peak_frames = 0
        self.closed = False
        self.reason = 'peer_closed'
        self.created = self.last_pong = self.last_ping = time.monotonic()
        self.nonce = None
        self.rates = deque()
        self.sender = None
        writer.transport.set_write_buffer_limits(high=32768, low=8192)
        sock = writer.get_extra_info('socket')
        if sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, server.config.socket_send_bytes)

    def send(self, message):
        if self.closed:
            return False
        try:
            raw = encode_frame(message)
        except AppError:
            self.server.log.emit('outbound_too_large', connection_id=self.id, kind=message.get('type'))
            # Responses fail explicitly rather than silently leaving clients waiting.
            if message.get('type') == 'RESPONSE':
                raw = encode_frame({'type': 'RESPONSE', 'request_id': message.get('request_id'), 'ok': False,
                                    'error': {'code': 'RESPONSE_TOO_LARGE', 'message': '结果过大，请缩小分页范围'}})
            else:
                self.close('outbound_too_large')
                return False
        if self.queue.full() or self.pending_bytes + len(raw) > self.server.config.queue_bytes:
            self.close('queue_overflow')
            return False
        self.pending_bytes += len(raw)
        self.queue.put_nowait(raw)
        self.peak_bytes = max(self.peak_bytes, self.pending_bytes)
        self.peak_frames = max(self.peak_frames, self.queue.qsize())
        return True

    def close(self, reason='peer_closed'):
        if not self.closed:
            self.reason = reason
            self.closed = True
            self.writer.transport.abort()

    async def _send_loop(self):
        try:
            while not self.closed:
                raw = await self.queue.get()
                self.writer.write(raw)
                await asyncio.wait_for(self.writer.drain(), self.server.config.write_timeout)
                self.pending_bytes -= len(raw)
        except TimeoutError:
            self.close('write_timeout')
        except (ConnectionError, OSError):
            self.close('write_error')

    async def run(self):
        self.sender = asyncio.create_task(self._send_loop())
        self.server.log.emit('connection_open', connection_id=self.id,
                             peer=str(self.writer.get_extra_info('peername')),
                             active_connections=len(self.server.connections))
        try:
            while not self.closed:
                message = await read_frame(self.reader, self.server.config.frame_timeout)
                await self.server.handle(self, message)
        except AppError as exc:
            self.send({'type': 'ERROR', 'error': {'code': exc.code, 'message': exc.message}})
            # Give an already queued protocol error one scheduling turn to flush.
            await asyncio.sleep(.015)
            self.close(exc.code.lower())
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            self.close('peer_closed')
        except asyncio.CancelledError:
            self.close('server_shutdown')
            raise
        except Exception as exc:
            self.server.log.emit('connection_error', connection_id=self.id, error_type=type(exc).__name__)
            self.close('internal_error')
        finally:
            self.close(self.reason)
            self.sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, ConnectionError, OSError):
                await self.sender
            await self.server.detached(self)
            self.server.log.emit('connection_close', connection_id=self.id,
                                 session_id=self.session.id if self.session else None,
                                 user_id=self.session.user['id'] if self.session else None,
                                 reason=self.reason, peak_queue_bytes=self.peak_bytes,
                                 peak_queue_frames=self.peak_frames,
                                 active_connections=len(self.server.connections))
