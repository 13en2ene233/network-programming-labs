from __future__ import annotations

import time
from collections import Counter, OrderedDict, deque

PACKET_EVENTS = {
    "data_tx": "sent", "receive_progress": "received", "retransmit": "retried", "drop": "dropped",
    "buffered": "buffered", "duplicate": "duplicate",
}
FAULT_EVENTS = {"drop", "reorder_delay", "duplicate_fault", "retransmit", "buffered", "duplicate", "bad_packet"}


class WebTrace:
    """Bounded, live view of one job's current UDP session."""

    def __init__(self) -> None:
        self.session: str | None = None
        self.generation: int | None = None
        self.packets: OrderedDict[int, dict] = OrderedDict()
        self.counts: Counter[str] = Counter()
        self.faults = deque(maxlen=8)
        self.timing = deque(maxlen=80)
        self.last_timing: dict | None = None
        self.timing_start: float | None = None
        self.next_sequence: int | None = None

    def observe(self, row: dict) -> None:
        event = row["event"]
        sid = row.get("session")
        generation = row.get("generation", self.generation)
        if event in ("handshake", "accepted") and (sid != self.session or generation != self.generation):
            self.__init__()
            self.session = sid
            self.generation = generation
        if not self.session or sid != self.session:
            return

        seq = row.get("seq")
        packet_key = PACKET_EVENTS.get(event)
        if packet_key and seq is not None and (event != "drop" or row.get("kind") == "DATA"):
            packet = self.packets.setdefault(seq, {"seq": seq})
            packet[packet_key] = True
            self.packets.move_to_end(seq)
            if len(self.packets) > 64:
                self.packets.popitem(last=False)
        if event == "data_tx":
            self.next_sequence = max(self.next_sequence or 0, seq + 1)

        if event in FAULT_EVENTS:
            self.counts[event] += 1
            self.faults.append({key: row[key] for key in ("event", "unix_s", "seq", "kind", "direction", "extra_ms")
                                if key in row})

        if "current_rto_ms" in row:
            self.observe_timing(row, event)

    def observe_timing(self, row: dict, event: str) -> None:
        now = time.perf_counter()
        if self.timing_start is None:
            self.timing_start = now
        point = dict(seconds=round(now - self.timing_start, 5), rto=row["current_rto_ms"], srtt=row.get("srtt_ms"))
        if event in ("handshake", "rto_update", "complete"):
            self.timing.append({**point, "backoff": row.get("trigger") == "timeout_backoff"})
        self.last_timing = point

    def snapshot(self) -> dict:
        timing = list(self.timing)
        if self.last_timing and (not timing or timing[-1]["seconds"] < self.last_timing["seconds"]):
            timing.append(self.last_timing)
        return dict(session=self.session, packets=[dict(packet) for packet in self.packets.values()],
                    counts=dict(self.counts), faults=list(self.faults), timing=timing,
                    next_sequence=self.next_sequence)
