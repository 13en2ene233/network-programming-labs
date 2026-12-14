from __future__ import annotations

import heapq
import itertools
import random
import selectors
import socket
import threading
import time
from dataclasses import asdict, dataclass

from .events import Events
from .protocol import Kind, Packet, ProtocolError, TransferError
from .receiver import Address


@dataclass(frozen=True)
class WeakLink:
    loss: float = 0
    delay_ms: int = 0
    reorder: float = 0
    duplicate: float = 0
    seed: int = 42

    def __post_init__(self) -> None:
        if not all(0 <= value <= 100 for value in (self.loss, self.reorder, self.duplicate)):
            raise TransferError("丢包、乱序和重复概率必须是 0–100 的百分数")
        if not 0 <= self.delay_ms <= 5000:
            raise TransferError("单向延迟必须是 0–5000 ms")

    @property
    def enabled(self) -> bool:
        return bool(self.loss or self.delay_ms or self.reorder or self.duplicate)


@dataclass(frozen=True)
class DropRule:
    direction: str
    kind: Kind
    seq: int
    count: int

    @classmethod
    def parse(cls, spec: str) -> DropRule:
        try:
            direction, kind, seq, count = spec.split(":")
            rule = cls(direction, Kind[kind.upper()], int(seq), int(count))
            if direction not in ("up", "down") or rule.seq < 0 or rule.count < 1:
                raise ValueError
        except (KeyError, ValueError) as exc:
            raise ValueError("丢包规则格式为 up:DATA:0:3 或 down:RESULT:0:1") from exc
        return rule


class Proxy:
    """Forward one sender's bidirectional UDP traffic through a scheduled weak link."""

    def __init__(self, bind: Address, destination: Address, config: WeakLink, events: Events,
                 rules: tuple[DropRule, ...] = ()):
        self.events = events
        self.config = config
        self.destination = destination
        self.client: Address | None = None
        self.random = {"up": random.Random(config.seed), "down": random.Random(config.seed + 1)}
        self.remaining = {(rule.direction, rule.kind, rule.seq): rule.count for rule in rules}
        self.serial = itertools.count()
        self.delayed: list[tuple[float, int, socket.socket, Address, bytes]] = []
        self.front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        try:
            for sock in (self.front, self.back):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            self.front.bind(bind)
            self.back.bind(("0.0.0.0", 0))
        except OSError:
            self.close()
            raise

    @property
    def address(self) -> Address:
        return self.front.getsockname()

    def serve(self, stop: threading.Event) -> None:
        host, port = self.address
        self.events.emit("proxy_listening", host=host, port=port, destination=self.destination,
                         config=asdict(self.config), scripted_drops=[(direction, kind.name, seq, count)
                             for (direction, kind, seq), count in self.remaining.items()])
        with selectors.DefaultSelector() as selector:
            selector.register(self.front, selectors.EVENT_READ, "up")
            selector.register(self.back, selectors.EVENT_READ, "down")
            while not stop.is_set():
                now = time.perf_counter()
                while self.delayed and self.delayed[0][0] <= now:
                    _, _, out, target, raw = heapq.heappop(self.delayed)
                    try:
                        out.sendto(raw, target)
                    except OSError as exc:
                        self.events.emit("proxy_send_error", message=str(exc))
                wait = max(0, min(0.05, self.delayed[0][0] - now)) if self.delayed else 0.05
                for key, _ in selector.select(wait):
                    try:
                        raw, peer = key.fileobj.recvfrom(65535)
                    except ConnectionResetError:
                        continue
                    if key.data == "up":
                        self.client = peer
                        self.schedule("up", self.back, self.destination, raw)
                    elif peer == self.destination and self.client is not None:
                        self.schedule("down", self.front, self.client, raw)
        self.events.emit("proxy_stopped")

    def schedule(self, direction: str, out: socket.socket, target: Address, raw: bytes) -> None:
        try:
            packet = Packet.decode(raw)
            key = (direction, packet.kind, packet.seq)
            details = dict(session=packet.session.hex, kind=packet.kind.name, seq=packet.seq)
        except ProtocolError:
            key = None
            details = {}
        if self.remaining.get(key, 0) > 0:
            self.remaining[key] -= 1
            self.events.emit("drop", direction=direction, reason="scripted", **details)
            return
        rng = self.random[direction]
        loss, reorder, duplicate = (rng.random() * 100 for _ in range(3))
        if loss < self.config.loss:
            self.events.emit("drop", direction=direction, reason="random", **details)
            return
        delivery = time.perf_counter() + self.config.delay_ms / 1000
        if reorder < self.config.reorder:
            extra_ms = max(20, self.config.delay_ms * 3)
            delivery += extra_ms / 1000
            self.events.emit("reorder_delay", direction=direction, extra_ms=extra_ms, **details)
        self.enqueue(delivery, out, target, raw)
        if duplicate < self.config.duplicate:
            self.enqueue(delivery + 0.004, out, target, raw)
            self.events.emit("duplicate_fault", direction=direction, **details)

    def enqueue(self, at: float, out: socket.socket, target: Address, raw: bytes) -> None:
        if len(self.delayed) >= 4096:
            self.events.emit("proxy_queue_full")
            return
        heapq.heappush(self.delayed, (at, next(self.serial), out, target, raw))

    def __enter__(self) -> Proxy:
        return self

    def start(self) -> None:
        self.thread = threading.Thread(target=self.serve, args=(self.stop,), daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
        self.front.close()
        self.back.close()

    def __exit__(self, *_exc: object) -> None:
        self.close()
