from __future__ import annotations

import hashlib
import json
import os
import struct
import tempfile
import time
import uuid
import zlib
from dataclasses import asdict, dataclass
from enum import IntEnum
from pathlib import Path, PureWindowsPath

MAGIC = b"P2FT"
VERSION = 1
HEADER = struct.Struct("!4sBB16sQH")
CHECKSUM = struct.Struct("!I")
MAX_PAYLOAD = 1150
MAX_DATAGRAM = HEADER.size + CHECKSUM.size + MAX_PAYLOAD
CHUNK_SIZE = 1100
MAX_WINDOW = 64
MAX_FILE_SIZE = 8 * 1024**3


class Kind(IntEnum):
    HELLO = 1
    ACCEPT = 2
    DATA = 3
    ACK = 4
    FIN = 5
    RESULT = 6
    ERROR = 7


class ProtocolError(ValueError):
    def __init__(self, message: str, session: uuid.UUID | None = None):
        super().__init__(message)
        self.session = session


class TransferError(Exception):
    """An error suitable for display at a transfer endpoint."""


class Paused(TransferError):
    pass


@dataclass(frozen=True)
class Packet:
    kind: Kind
    session: uuid.UUID
    seq: int = 0
    payload: bytes = b""

    def encode(self) -> bytes:
        if not 0 <= self.seq < 2**64 or len(self.payload) > MAX_PAYLOAD:
            raise ProtocolError("报文序号或载荷长度超出范围")
        header = HEADER.pack(MAGIC, VERSION, self.kind, self.session.bytes, self.seq, len(self.payload))
        crc = zlib.crc32(self.payload, zlib.crc32(header))
        return header + CHECKSUM.pack(crc) + self.payload

    @classmethod
    def decode(cls, raw: bytes) -> Packet:
        start = HEADER.size + CHECKSUM.size
        if len(raw) < start:
            raise ProtocolError("报文头不完整")
        magic, version, kind, session_bytes, seq, length = HEADER.unpack_from(raw)
        if magic != MAGIC or version != VERSION:
            raise ProtocolError("协议标记或版本无效")
        session = uuid.UUID(bytes=session_bytes)
        if length > MAX_PAYLOAD or len(raw) != start + length:
            raise ProtocolError("报文长度不符", session)
        payload = raw[start:]
        expected = CHECKSUM.unpack_from(raw, HEADER.size)[0]
        if zlib.crc32(payload, zlib.crc32(raw[:HEADER.size])) != expected:
            raise ProtocolError("CRC32 校验失败", session)
        try:
            return cls(Kind(kind), session, seq, payload)
        except ValueError as exc:
            raise ProtocolError("未知报文类型", session) from exc

    @classmethod
    def control(cls, kind: Kind, session: uuid.UUID, seq: int = 0, **fields: object) -> Packet:
        return cls(kind, session, seq, json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode())

    def fields(self) -> dict:
        try:
            fields = json.loads(self.payload)
        except (ValueError, RecursionError) as exc:
            raise ProtocolError("控制报文 JSON 无效", self.session) from exc
        if type(fields) is not dict:
            raise ProtocolError("控制报文必须是 JSON 对象", self.session)
        return fields


def valid_digest(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def valid_token(value: object) -> bool:
    return isinstance(value, str) and len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def validate_name(name: object) -> None:
    if not isinstance(name, str) or not 1 <= len(name) <= 180:
        raise ProtocolError("文件名为空或太长")
    if name.endswith((".", " ")) or any(ord(c) < 32 or c in '<>:"/\\|?*' for c in name):
        raise ProtocolError("文件名包含非法字符")
    if PureWindowsPath(name).is_reserved():
        raise ProtocolError("文件名为 Windows 保留名称")
    try:
        encoded_length = len(name.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ProtocolError("文件名不是有效的 Unicode 文本") from exc
    if encoded_length > 240:
        raise ProtocolError("文件名编码后太长")


@dataclass(frozen=True)
class FileInfo:
    name: str
    size: int
    chunks: int
    chunk_size: int
    sha256: str

    @classmethod
    def parse(cls, fields: dict) -> FileInfo:
        name = fields.get("name")
        size = fields.get("size")
        chunks = fields.get("chunks")
        chunk_size = fields.get("chunk_size")
        digest = fields.get("sha256")
        validate_name(name)
        if type(size) is not int or not 0 <= size <= MAX_FILE_SIZE:
            raise ProtocolError("文件大小超出 0–8 GiB 范围")
        if type(chunk_size) is not int or not 1 <= chunk_size <= CHUNK_SIZE:
            raise ProtocolError("分片大小无效")
        if type(chunks) is not int or chunks != (size + chunk_size - 1) // chunk_size:
            raise ProtocolError("分片数和文件大小不符")
        if not valid_digest(digest):
            raise ProtocolError("SHA-256 摘要无效")
        return cls(name, size, chunks, chunk_size, digest)

    def bytes_at(self, prefix: int) -> int:
        return min(prefix * self.chunk_size, self.size)

    def part_length(self, seq: int) -> int:
        return self.bytes_at(seq + 1) - self.bytes_at(seq)

    def fields(self) -> dict:
        return asdict(self)


def file_sha256(path: Path, check_stop=lambda: None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            check_stop()
            digest.update(block)
    return digest.hexdigest()


def write_json(path: Path, data: dict) -> None:
    """Commit a checkpoint with a same-directory atomic replacement."""
    fd, temporary_name = tempfile.mkstemp(prefix=".write-", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        # A Windows reader can temporarily prevent replacement of either file.
        for delay in (0.01, 0.02, 0.04, 0.08, 0.16, 0.25, 0.25, 0):
            try:
                os.replace(temporary, path)
                break
            except OSError as exc:
                if not delay or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass  # Preserve the original error if Windows still holds the temporary file.
        raise
