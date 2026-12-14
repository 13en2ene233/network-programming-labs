from __future__ import annotations

import hashlib
import json
import os
import socket
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .events import Events
from .faults import Proxy, WeakLink
from .protocol import (
    CHUNK_SIZE, MAX_FILE_SIZE, MAX_WINDOW, FileInfo, Kind, Packet, Paused,
    ProtocolError, TransferError, file_sha256, valid_token, write_json,
)
from .receiver import Address
from .rto import AdaptiveRto

STATE_DIR = Path(".send-state")
DEFAULT_PORT = 49720
MAX_ATTEMPTS = 24
NONFATAL_ERRORS = {"bad_packet", "bad_data"}


def endpoint(host: str, port: int) -> Address:
    if not host or not 1 <= port <= 65535:
        raise TransferError("请输入有效的接收地址和 1–65535 范围内的端口")
    try:
        address = socket.gethostbyname(host)
    except OSError as exc:
        raise TransferError(f"无法解析 IPv4 接收地址：{host}") from exc
    if address == "0.0.0.0":
        raise TransferError("发送目标不能是 0.0.0.0，请填写接收端的实际地址")
    return address, port


@dataclass(frozen=True)
class Options:
    window: int = 16
    rto_ms: int = 300
    state_dir: Path = STATE_DIR
    resume: bool = False
    adaptive_rto: bool = False


def send_file(path: Path, target: Address, options: Options, config: WeakLink,
              events: Events, stop: threading.Event, via: Address | None = None) -> dict:
    sender = Sender(options, events, stop)
    if via is not None and config.enabled:
        raise TransferError("使用外部注入器时请在 proxy 进程设置弱网参数")
    if config.enabled:
        with Proxy(("127.0.0.1", 0), target, config, events) as proxy:
            proxy.start()
            return sender.run(path, target, via=proxy.address)
    return sender.run(path, target, via=via)


class Sender:
    def __init__(self, options: Options, events: Events, stop: threading.Event):
        if not 1 <= options.window <= MAX_WINDOW or not 30 <= options.rto_ms <= 10000:
            raise TransferError(f"发送窗口须为 1–{MAX_WINDOW}，RTO 须为 30–10000 ms")
        self.options = options
        self.events = events
        self.stop = stop
        self.rto = options.rto_ms / 1000
        self.timer = AdaptiveRto(self.rto) if options.adaptive_rto else None
        self.retransmissions = 0
        self.confirmed = 0

    def timing(self) -> dict:
        timer = self.timer
        return dict(
            rto_mode="adaptive" if timer else "fixed",
            current_rto_ms=round(1000 * (timer.seconds if timer else self.rto), 1),
            srtt_ms=round(1000 * timer.srtt, 1) if timer and timer.srtt is not None else None,
        )

    def check_stop(self) -> None:
        if self.stop.is_set():
            raise Paused("传输已暂停，可用相同文件和地址恢复")

    def prepare(self, path: Path, destination: Address) -> tuple[FileInfo, uuid.UUID, int]:
        if not path.is_file():
            raise TransferError(f"源文件不存在或不是普通文件：{path}")
        stat = path.stat()
        size = stat.st_size
        if size > MAX_FILE_SIZE:
            raise TransferError("文件超过 8 GiB 上限")
        self.events.emit("hashing", file=str(path), total=size)
        self.check_stop()
        digest = file_sha256(path, self.check_stop)
        after = path.stat()
        if (stat.st_size, stat.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise TransferError("源文件在计算 SHA-256 时发生变化")
        info = FileInfo.parse(dict(name=path.name, size=size, chunks=(size + CHUNK_SIZE - 1) // CHUNK_SIZE,
                                   chunk_size=CHUNK_SIZE, sha256=digest))
        path_key = json.dumps([os.path.normcase(str(path)), *destination], ensure_ascii=False)
        key = hashlib.sha256(path_key.encode()).hexdigest()
        state_dir = self.options.state_dir
        state_dir.mkdir(parents=True, exist_ok=True)
        checkpoint = state_dir / f"{key}.json"
        if self.options.resume:
            if not checkpoint.is_file():
                raise TransferError("未找到该文件和地址的发送记录，请先开始一次新传输")
            try:
                state = json.loads(checkpoint.read_text(encoding="utf-8"))
                if not valid_token(state["session"]) or type(state["generation"]) is not int:
                    raise ValueError("会话 ID 或轮次无效")
                sid = uuid.UUID(hex=state["session"])
                generation = state["generation"] + 1
            except (KeyError, ValueError, TypeError) as exc:
                raise TransferError("发送端的恢复记录无效，请开始一次新传输") from exc
            if state.get("info") != info.fields():
                raise TransferError("源文件已变化，无法续传原会话，请开始新传输")
        else:
            sid = uuid.uuid4()
            generation = 1
        write_json(checkpoint, dict(session=sid.hex, generation=generation, info=info.fields()))
        return info, sid, generation

    def run(self, path: Path, destination: Address, via: Address | None = None) -> dict:
        path = path.absolute()
        info, sid, generation = self.prepare(path, destination)
        attempt = uuid.uuid4().hex
        hello = Packet.control(Kind.HELLO, sid, **info.fields(), window=self.options.window,
                               generation=generation, attempt=attempt)
        self.events.emit("handshake", session=sid.hex, destination=destination, generation=generation,
                         resume=self.options.resume, window=self.options.window, rto_ms=self.options.rto_ms,
                         sha256=info.sha256, total=info.size, **self.timing())
        started = time.perf_counter()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, path.open("rb") as source:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
                sock.connect(via or destination)
                response = self.exchange(sock, hello, Kind.ACCEPT, attempt=attempt)
                window = response.fields().get("window")
                if (type(window) is not int or not 1 <= window <= self.options.window
                        or response.seq > info.chunks):
                    raise TransferError("接收端协商的窗口或断点位置无效")
                initial = response.seq
                self.confirmed = info.bytes_at(initial)
                self.events.emit("accepted", session=sid.hex, window=window, offset=initial, confirmed=self.confirmed,
                                 total=info.size, **self.timing())
                self.send_data(sock, source, info, sid, initial, window)
                self.events.emit("verification_started", session=sid.hex, sha256=info.sha256)
                end = Packet(Kind.FIN, sid, info.chunks)
                response = self.exchange(sock, end, Kind.RESULT)
        except Paused:
            self.events.emit("paused", session=sid.hex, confirmed=self.confirmed, total=info.size)
            raise
        fields = response.fields()
        if response.seq != info.chunks or fields.get("ok") is not True or fields.get("sha256") != info.sha256:
            self.events.emit("verification_failed", session=sid.hex, sha256=info.sha256,
                             receiver_sha256=fields.get("sha256"))
            raise TransferError(f"接收端未通过 SHA-256 校验（本地 {info.sha256}，接收端 {fields.get('sha256')}）")
        elapsed = max(time.perf_counter() - started, 1e-9)
        delivered = info.size - info.bytes_at(initial)
        result = dict(session=sid.hex, name=info.name, output=fields.get("output"), total=info.size,
                      resume_chunk=initial, resume_bytes=info.bytes_at(initial), newly_confirmed_bytes=delivered,
                      elapsed_s=round(elapsed, 6), throughput_mib_s=round(delivered / elapsed / 1024**2, 6),
                      retransmissions=self.retransmissions, window=window, rto_ms=self.options.rto_ms,
                      sha256=info.sha256, receiver_sha256=fields["sha256"], ok=True, **self.timing())
        self.events.emit("complete", **result)
        return result

    def poll(self, sock: socket.socket, sid: uuid.UUID, deadline: float) -> Packet | None:
        self.check_stop()
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return None
        sock.settimeout(min(remaining, 0.05))
        try:
            wire = sock.recv(65535)
        except (socket.timeout, ConnectionResetError, ConnectionRefusedError):
            return None
        try:
            packet = Packet.decode(wire)
            if packet.session != sid:
                return None
            if packet.kind == Kind.ERROR:
                fields = packet.fields()
                if fields.get("code") in NONFATAL_ERRORS:
                    self.events.emit("packet_rejected", session=sid.hex, message=fields.get("message"))
                    return None
                raise TransferError(f"接收端错误：{fields.get('message', '未知错误')}")
            return packet
        except ProtocolError as exc:
            self.events.emit("bad_reply", session=sid.hex, message=str(exc))
            return None

    def exchange(self, sock: socket.socket, request: Packet, expected: Kind, attempt: str = "") -> Packet:
        if request.kind == Kind.FIN:
            interval = max(self.rto, 0.5)
            overall_deadline = time.perf_counter() + 180
        else:
            interval = self.rto
            overall_deadline = time.perf_counter() + MAX_ATTEMPTS * interval
        wire = request.encode()
        tries = 0
        while tries == 0 or time.perf_counter() < overall_deadline:
            self.check_stop()
            tries += 1
            try:
                sock.send(wire)
            except (ConnectionResetError, ConnectionRefusedError):
                pass
            self.events.emit("control_tx", session=request.session.hex, kind=request.kind.name, attempt=tries)
            deadline = min(time.perf_counter() + interval, overall_deadline)
            while time.perf_counter() < deadline:
                packet = self.poll(sock, request.session, deadline)
                if packet is None or packet.kind != expected:
                    continue
                try:
                    fields = packet.fields()
                except ProtocolError as exc:
                    self.events.emit("bad_reply", session=request.session.hex, message=str(exc))
                    continue
                if not attempt or fields.get("attempt") == attempt:
                    return packet
        raise TransferError(f"等待 {expected.name} 超时，检查对端和网络后可尝试恢复")

    def send_data(self, sock: socket.socket, source: BinaryIO, info: FileInfo, sid: uuid.UUID,
                  initial: int, window: int) -> None:
        source.seek(info.bytes_at(initial))
        base = next_seq = initial
        inflight: dict[int, tuple[bytes, float, int]] = {}
        timer = self.timer
        adaptive_deadline = None
        while base < info.chunks:
            self.check_stop()
            while next_seq < min(base + window, info.chunks):
                length = info.part_length(next_seq)
                payload = source.read(length)
                if len(payload) != length:
                    raise TransferError("源文件在传输过程中被截断")
                wire = Packet(Kind.DATA, sid, next_seq, payload).encode()
                sent = time.perf_counter()
                self.send_fragment(sock, sid, next_seq, wire, 1)
                inflight[next_seq] = (wire, sent, 1)
                next_seq += 1
            wire, sent_at, tries = inflight[base]
            deadline = adaptive_deadline
            if deadline is None:
                deadline = sent_at + (timer.seconds if timer else self.rto)
            if time.perf_counter() >= deadline:
                if tries >= MAX_ATTEMPTS:
                    raise TransferError(f"分片 {base} 达到重传上限，检查网络后可尝试恢复")
                self.retransmissions += 1
                resent = time.perf_counter()
                self.send_fragment(sock, sid, base, wire, tries + 1)
                inflight[base] = (wire, resent, tries + 1)
                if timer:
                    previous = timer.seconds
                    timer.back_off()
                    adaptive_deadline = resent + timer.seconds
                    self.events.emit("rto_update", session=sid.hex, trigger="timeout_backoff", seq=base,
                                     previous_rto_ms=round(previous * 1000, 1), **self.timing())
                continue
            packet = self.poll(sock, sid, deadline)
            if packet is not None and packet.kind == Kind.ACK and not packet.payload and base < packet.seq <= next_seq:
                if timer:
                    acked_at = time.perf_counter()
                    # A cumulative jump or retransmission makes the ACK timing ambiguous.
                    if packet.seq == base + 1 and tries == 1:
                        sample = acked_at - sent_at
                        previous = timer.seconds
                        first_sample = timer.srtt is None
                        timer.observe(sample)
                        if first_sample or round(previous * 1000) != round(timer.seconds * 1000):
                            self.events.emit("rto_update", session=sid.hex, trigger="rtt_sample", ack=packet.seq,
                                             sample_rtt_ms=round(sample * 1000, 1),
                                             previous_rto_ms=round(previous * 1000, 1), **self.timing())
                    adaptive_deadline = acked_at + timer.seconds if packet.seq < next_seq else None
                for seq in range(base, packet.seq):
                    del inflight[seq]
                base = packet.seq
                self.confirmed = info.bytes_at(base)
                self.events.emit("progress", session=sid.hex, ack=base, confirmed=self.confirmed,
                                 total=info.size, retransmissions=self.retransmissions, **self.timing())

    def send_fragment(self, sock: socket.socket, sid: uuid.UUID, seq: int, wire: bytes, attempt: int) -> None:
        try:
            sock.send(wire)
        except (ConnectionResetError, ConnectionRefusedError):
            pass
        self.events.emit("data_tx" if attempt == 1 else "retransmit", session=sid.hex, seq=seq,
                         attempt=attempt, reason="initial" if attempt == 1 else "ack_timeout")
