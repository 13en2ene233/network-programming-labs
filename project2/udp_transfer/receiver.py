from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .events import Events
from .protocol import (
    MAX_WINDOW, FileInfo, Kind, Packet, ProtocolError, TransferError,
    file_sha256, valid_token, validate_name, write_json,
)

Address = tuple[str, int]
MAX_ACTIVE = 16
IDLE_SECONDS = 60


@dataclass
class Session:
    id: uuid.UUID
    info: FileInfo
    directory: Path
    prefix: int = 0
    status: str = "receiving"
    output: str = ""
    actual_sha256: str = ""
    generation: int = 0
    attempt: str = ""
    peer: Address | None = None
    window: int = 1
    pending: dict[int, bytes] = field(default_factory=dict)
    activity: float = field(default_factory=time.monotonic)

    @property
    def part(self) -> Path:
        return self.directory / f"{self.id.hex}.part"

    @property
    def checkpoint(self) -> Path:
        return self.directory / f"{self.id.hex}.json"

    def save(self) -> None:
        write_json(self.checkpoint, dict(
            info=self.info.fields(), prefix=self.prefix, status=self.status,
            output=self.output, actual_sha256=self.actual_sha256,
            generation=self.generation, attempt=self.attempt,
        ))


class Receiver:
    def __init__(self, output: Path, window: int, events: Events):
        if not 1 <= window <= MAX_WINDOW:
            raise TransferError(f"接收窗口必须在 1–{MAX_WINDOW} 之间")
        self.output = output.resolve()
        self.directory = self.output / ".udp-transfer"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.window = window
        self.events = events
        self.active: dict[uuid.UUID, Session] = {}
        self.storage_failures: dict[tuple[uuid.UUID, Address], Packet] = {}

    def serve(self, bind: Address, stop: threading.Event) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            sock.bind(bind)
            sock.settimeout(0.1)
            host, port = sock.getsockname()
            self.events.emit("listening", host=host, port=port, output=str(self.output))
            sweep = time.monotonic()
            while not stop.is_set():
                now = time.monotonic()
                if now >= sweep:
                    self.active = {sid: session for sid, session in self.active.items()
                                   if now - session.activity < IDLE_SECONDS}
                    sweep = now + 1
                try:
                    raw, peer = sock.recvfrom(65535)
                except (socket.timeout, ConnectionResetError):
                    continue
                reply = self.handle(raw, peer)
                if reply is not None:
                    try:
                        sock.sendto(reply.encode(), peer)
                    except OSError as exc:
                        self.events.emit("reply_error", session=reply.session.hex, message=str(exc))
            self.events.emit("receiver_stopped")

    def handle(self, raw: bytes, peer: Address) -> Packet | None:
        try:
            packet = Packet.decode(raw)
        except ProtocolError as exc:
            sid = exc.session
            self.events.emit("bad_packet", session=sid.hex if sid else None, message=str(exc))
            if sid is not None and sid in self.active and self.active[sid].peer == peer:
                return self.error(sid, "bad_packet", str(exc))
            return None
        try:
            if packet.kind == Kind.HELLO:
                return self.hello(packet, peer)
            session = self.active.get(packet.session)
            if session is None or session.peer != peer:
                if failure := self.storage_failures.get((packet.session, peer)):
                    return failure
                return self.error(packet.session, "unknown_session", "未知会话或发送端已变化，请重新握手")
            session.activity = time.monotonic()
            if packet.kind == Kind.DATA:
                return self.data(session, packet)
            if packet.kind == Kind.FIN:
                return self.finish(session, packet)
            return self.error(packet.session, "unexpected_kind", "接收端只接受 HELLO、DATA 和 FIN")
        except ProtocolError as exc:
            return self.error(packet.session, "invalid_request", str(exc))
        except (OSError, TransferError, ValueError, KeyError, TypeError) as exc:
            self.active.pop(packet.session, None)
            winerror = getattr(exc, "winerror", None)
            reason = f"Windows 错误 {winerror}" if winerror is not None else (getattr(exc, "strerror", None) or str(exc))
            reply = self.error(packet.session, "storage_error",
                               f"无法写入文件或恢复记录（{reason}）。请检查接收目录后恢复发送。", detail=str(exc))
            self.storage_failures[packet.session, peer] = reply
            if len(self.storage_failures) > MAX_ACTIVE:
                del self.storage_failures[next(iter(self.storage_failures))]
            return reply

    def error(self, sid: uuid.UUID, code: str, message: str, **details: str) -> Packet:
        self.events.emit("request_error", session=sid.hex, code=code, message=message, **details)
        return Packet.control(Kind.ERROR, sid, code=code, message=message[:200])

    def load(self, candidate: Session) -> Session:
        state = json.loads(candidate.checkpoint.read_text(encoding="utf-8"))
        if FileInfo.parse(state["info"]) != candidate.info:
            raise ProtocolError("会话已绑定到另一份文件")
        candidate.prefix = state["prefix"]
        candidate.status = state["status"]
        candidate.output = state["output"]
        candidate.actual_sha256 = state["actual_sha256"]
        candidate.generation = state["generation"]
        candidate.attempt = state["attempt"]
        if (type(candidate.prefix) is not int or not 0 <= candidate.prefix <= candidate.info.chunks
                or type(candidate.generation) is not int or candidate.generation < 1
                or not valid_token(candidate.attempt)
                or candidate.status not in ("receiving", "finalizing", "complete", "failed")):
            raise TransferError("断点记录无效")
        if candidate.output:
            output = Path(candidate.output)
            if output.name != candidate.output or "\\" in candidate.output or ":" in candidate.output:
                raise TransferError("断点记录中的目标文件名无效")
        if candidate.status == "receiving":
            expected = candidate.info.bytes_at(candidate.prefix)
            with candidate.part.open("r+b") as stream:
                length = stream.seek(0, os.SEEK_END)
                if length < expected:
                    raise TransferError("临时文件比已确认的进度短")
                if length > expected:
                    stream.truncate(expected)
        return candidate

    def hello(self, packet: Packet, peer: Address) -> Packet:
        fields = packet.fields()
        info = FileInfo.parse(fields)
        requested, generation, attempt = fields.get("window"), fields.get("generation"), fields.get("attempt")
        if (packet.seq != 0 or type(requested) is not int or not 1 <= requested <= MAX_WINDOW
                or type(generation) is not int or not 1 <= generation < 2**63 or not valid_token(attempt)):
            raise ProtocolError("握手窗口、轮次或标识无效")
        session = self.active.get(packet.session)
        if session is None:
            if len(self.active) >= MAX_ACTIVE:
                return self.error(packet.session, "busy", "接收端活跃会话已满")
            session = Session(packet.session, info, self.directory)
            if session.checkpoint.exists():
                session = self.load(session)
            else:
                with session.part.open("wb") as stream:
                    stream.flush()
                    os.fsync(stream.fileno())
        if session.info != info:
            raise ProtocolError("会话已绑定到另一份文件")
        if generation < session.generation or (generation == session.generation and attempt != session.attempt):
            return self.error(packet.session, "stale_attempt", "收到旧传输轮次，请使用最新保存的会话恢复")
        if generation != session.generation:
            session.pending.clear()
            session.generation = generation
            session.attempt = attempt
            session.save()
        if session.status == "finalizing":
            self.publish(session)
        if session.status == "complete" and not (self.output / session.output).is_file():
            raise TransferError("接收完成后的文件已被移走")
        session.peer = peer
        session.window = min(self.window, requested)
        session.activity = time.monotonic()
        self.active[session.id] = session
        self.storage_failures.pop((session.id, peer), None)
        self.events.emit("accepted", session=session.id.hex, window=session.window, offset=session.prefix,
                         generation=generation, name=info.name, total=info.size, status=session.status,
                         confirmed=info.bytes_at(session.prefix))
        return Packet.control(Kind.ACCEPT, session.id, session.prefix, window=session.window, attempt=attempt)

    def data(self, session: Session, packet: Packet) -> Packet:
        seq = packet.seq
        info = session.info
        if seq >= info.chunks or len(packet.payload) != info.part_length(seq):
            return self.error(session.id, "bad_data", "数据分片序号或长度不符")
        if seq < session.prefix or seq in session.pending:
            self.events.emit("duplicate", session=session.id.hex, seq=seq, ack=session.prefix)
        elif seq >= session.prefix + session.window:
            self.events.emit("out_of_window", session=session.id.hex, seq=seq, ack=session.prefix)
        elif session.status == "receiving":
            session.pending[seq] = packet.payload
            if seq == session.prefix:
                old = session.prefix
                end = old
                with session.part.open("r+b") as stream:
                    stream.seek(info.bytes_at(old))
                    while end in session.pending:
                        stream.write(session.pending[end])
                        end += 1
                    stream.flush()
                    os.fsync(stream.fileno())
                session.prefix = end
                session.save()
                for advanced in range(old, end):
                    del session.pending[advanced]
                self.events.emit("receive_progress", session=session.id.hex, seq=seq, ack=end,
                                 confirmed=info.bytes_at(end), total=info.size)
            else:
                self.events.emit("buffered", session=session.id.hex, seq=seq, ack=session.prefix)
        return Packet(Kind.ACK, session.id, session.prefix)

    def finish(self, session: Session, packet: Packet) -> Packet:
        if packet.payload or packet.seq != session.info.chunks:
            return self.error(session.id, "bad_finish", "结束报文序号或载荷错误")
        if session.prefix != session.info.chunks:
            return self.error(session.id, "incomplete", f"文件尚未完整，下一片为 {session.prefix}")
        if session.status == "receiving":
            session.actual_sha256 = file_sha256(session.part)
            if session.actual_sha256 != session.info.sha256:
                session.status = "failed"
                session.save()
                session.part.unlink(missing_ok=True)
            else:
                session.output = self.pick_name(session)
                session.status = "finalizing"
                session.save()
        if session.status == "finalizing":
            self.publish(session)
        success = session.status == "complete"
        self.events.emit("verified", session=session.id.hex, ok=success, sha256=session.actual_sha256,
                         expected_sha256=session.info.sha256, output=session.output)
        return Packet.control(Kind.RESULT, session.id, session.prefix, ok=success, sha256=session.actual_sha256,
                              output=session.output, message="SHA-256 一致" if success else "SHA-256 不一致")

    def pick_name(self, session: Session) -> str:
        name = session.info.name
        if not os.path.lexists(self.output / name):
            return name
        base = f"{session.id.hex[:12]}-{name[:54]}".rstrip(" .")
        name = base
        counter = 1
        while os.path.lexists(self.output / name):
            name = f"{base}-{counter}"
            counter += 1
        validate_name(name)
        return name

    def publish(self, session: Session) -> None:
        target = self.output / session.output
        while session.part.exists():
            try:
                if os.name == "nt":
                    session.part.rename(target)
                else:
                    os.link(session.part, target)
                    session.part.unlink()
                break
            except FileExistsError:
                if os.path.samefile(session.part, target):
                    session.part.unlink()
                    break
                session.output = self.pick_name(session)
                target = self.output / session.output
                session.save()
        else:
            if not target.is_file() or file_sha256(target) != session.info.sha256:
                raise TransferError("无法恢复已发布的成品")
        session.status = "complete"
        session.save()
