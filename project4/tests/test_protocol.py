import asyncio
import importlib.util
import json
import struct

import pytest


def test_protocol_module_exists():
    assert importlib.util.find_spec('quiz.protocol') is not None


@pytest.mark.asyncio
async def test_split_header_body_and_coalesced_frames():
    from quiz.protocol import encode_frame, read_frame
    reader = asyncio.StreamReader()
    one = {'text': '网络编程'}
    raw = encode_frame(one) + encode_frame({'seq': 2})
    async def feed():
        for chunk in [raw[:1], raw[1:3], raw[3:7], raw[7:]]:
            reader.feed_data(chunk)
            await asyncio.sleep(.001)
    task = asyncio.create_task(feed())
    assert await read_frame(reader) == one
    assert await read_frame(reader) == {'seq': 2}
    await task
    assert struct.unpack('!I', raw[:4])[0] == len(json.dumps(one, ensure_ascii=False, separators=(',', ':')).encode())


@pytest.mark.parametrize('raw', [struct.pack('!I', 0), struct.pack('!I', 65537), b'\x00\x00\x00\x01{', b'\x00\x00\x00\x02[]'])
@pytest.mark.asyncio
async def test_bad_frame_rejected(raw):
    from quiz.protocol import read_frame
    from quiz.errors import AppError
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    with pytest.raises(AppError):
        await read_frame(reader)


@pytest.mark.asyncio
async def test_partial_header_has_shared_deadline():
    from quiz.protocol import read_frame
    from quiz.errors import AppError
    reader = asyncio.StreamReader()
    reader.feed_data(b'\x00')
    with pytest.raises(AppError) as caught:
        await read_frame(reader, timeout=.02)
    assert caught.value.code == 'FRAME_TIMEOUT'


def test_strict_json_and_request_envelope():
    from quiz.protocol import validate_request, encode_frame
    from quiz.errors import AppError
    with pytest.raises(AppError):
        validate_request({'version': 1, 'type': 'CHAT', 'request_id': 'x', 'payload': []})
    with pytest.raises(AppError):
        encode_frame({'x': float('nan')})
    assert validate_request({'version': 1, 'type': 'CHAT', 'request_id': 'x', 'payload': {'text': 'hi'}})['type'] == 'CHAT'
