"""Four-byte length framing; one read is never assumed to be one message."""
import asyncio
import json
import struct

from .errors import AppError

MAX_FRAME = 65536


def encode_frame(message: dict) -> bytes:
    try:
        data = json.dumps(message, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, TypeError) as exc:
        raise AppError('INVALID_JSON', '消息不是有效JSON') from exc
    if not 0 < len(data) <= MAX_FRAME:
        raise AppError('INVALID_LENGTH', '消息长度超出1—65536字节范围')
    return struct.pack('!I', len(data)) + data


def decode_json(data: bytes) -> dict:
    def invalid_constant(value):
        raise ValueError(value)
    try:
        message = json.loads(data.decode('utf-8'), parse_constant=invalid_constant)
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise AppError('INVALID_JSON', '无法解析消息JSON') from exc
    if not isinstance(message, dict):
        raise AppError('INVALID_JSON', '消息必须是JSON对象')
    return message


async def read_frame(reader: asyncio.StreamReader, timeout: float = 5) -> dict:
    # Idle time is handled by the connection heartbeat/login deadline.
    first = await reader.readexactly(1)
    try:
        async with asyncio.timeout(timeout):
            header = first + await reader.readexactly(3)
            length = struct.unpack('!I', header)[0]
            if not 0 < length <= MAX_FRAME:
                raise AppError('INVALID_LENGTH', '消息长度超出1—65536字节范围')
            return decode_json(await reader.readexactly(length))
    except TimeoutError as exc:
        raise AppError('FRAME_TIMEOUT', '半包未在期限内接收完整') from exc


def validate_request(message: dict) -> dict:
    if message.get('version') != 1 or isinstance(message.get('version'), bool):
        raise AppError('BAD_VERSION', '不支持此协议版本')
    kind, rid = message.get('type'), message.get('request_id')
    if not isinstance(kind, str) or not kind or len(kind) > 48:
        raise AppError('INVALID_REQUEST', '缺少有效消息类型')
    if not isinstance(rid, str) or not 1 <= len(rid) <= 80:
        raise AppError('INVALID_REQUEST', '缺少有效request_id')
    if not isinstance(message.get('payload', {}), dict):
        raise AppError('INVALID_REQUEST', 'payload必须是对象')
    return message
