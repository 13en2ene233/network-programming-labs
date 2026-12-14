from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .protocol import valid_token

LOG_NAME = re.compile(r"(send|receive)-[0-9a-f]{12}\.jsonl")
SESSIONS_PER_PAGE = 16
EVENTS_PER_PAGE = 60
SCAN_PER_PAGE = 256 * 1024
PHASE = {
    "handshake": "transferring", "accepted": "transferring", "paused": "paused", "complete": "complete",
    "failed": "failed", "verification_failed": "failed",
}
METRICS = ("total", "confirmed", "resume_chunk", "elapsed_s", "throughput_mib_s", "output", "ok",
           "rto_mode", "current_rto_ms", "srtt_ms")


def decode_row(line: bytes) -> dict | None:
    try:
        row = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) and isinstance(row.get("unix_s"), (int, float)) else None


@dataclass
class SessionLog:
    started: float
    first: int
    updated: float = 0
    phase_at: float = 0
    phase: str = "transferring"
    retransmissions: int = 0
    fields: dict = field(default_factory=dict)

    def observe(self, row: dict, name: str) -> None:
        self.updated = row["unix_s"]
        event = row.get("event")
        phase = PHASE.get(event)
        if event == "verified":
            phase = "complete" if row.get("ok") else "failed"
        if event == "request_error" and row.get("code") == "storage_error":
            phase = "failed"
        if phase:
            self.phase, self.phase_at = phase, self.updated
        if event == "retransmit":
            self.retransmissions += 1
        if original := row.get("name") or name:
            self.fields["name"] = original
        if event == "accepted":
            self.fields["resume_chunk"] = row.get("offset", 0)
        self.fields.update({key: row[key] for key in METRICS if key in row})
        if event == "complete":
            self.fields["confirmed"] = row["total"]


@dataclass
class LogIndex:
    identity: int
    cursor: int = 0
    last_session: str = ""
    source_name: str = ""
    sessions: dict[str, SessionLog] = field(default_factory=dict)

    def extend(self, path: Path, length: int) -> None:
        with path.open("rb") as stream:
            stream.seek(self.cursor)
            while self.cursor < length:
                start = self.cursor
                line = stream.readline(length - start)
                if not line.endswith(b"\n"):
                    break
                self.cursor += len(line)
                if row := decode_row(line):
                    self.observe(path.name.startswith("send-"), row, start)

    def observe(self, sending: bool, row: dict, start: int) -> None:
        if sending and row.get("event") == "hashing" and isinstance(row.get("file"), str):
            self.source_name = Path(row["file"]).name
        sid = row.get("session")
        if not valid_token(sid):
            sid = self.last_session if sending else ""
        if not sid:
            return
        # A receiver can see errors for packets that never established a session.
        if sid not in self.sessions and row.get("event") not in ("handshake", "accepted"):
            return
        self.last_session = sid
        if sid not in self.sessions:
            self.sessions[sid] = SessionLog(row["unix_s"], 0 if sending else start)
        self.sessions[sid].observe(row, self.source_name)


class WebHistory:
    """Derive session history from the existing append-only web JSONL logs."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.index: dict[str, LogIndex] = {}
        self.lock = threading.Lock()

    def sources(self) -> list[dict]:
        if not self.directory.is_dir():
            return []
        entries = []
        for path in self.directory.iterdir():
            match = LOG_NAME.fullmatch(path.name)
            if match and not path.is_symlink() and path.is_file():
                info = path.stat()
                entries.append(dict(file=path.name, role=match[1], size=info.st_size,
                                    updated=info.st_mtime, identity=info.st_ino))
        return sorted(entries, key=lambda entry: (entry["updated"], entry["file"]), reverse=True)

    def update(self) -> list[dict]:
        entries = self.sources()
        self.index = {entry["file"]: self.index[entry["file"]] for entry in entries if entry["file"] in self.index}
        for entry in entries:
            name = entry["file"]
            index = self.index.get(name)
            if index is None or index.identity != entry["identity"] or index.cursor > entry["size"]:
                index = self.index[name] = LogIndex(entry["identity"])
            if index.cursor < entry["size"]:
                index.extend(self.directory / name, entry["size"])
        return entries

    def list(self, offset: int, active: set[str]) -> dict:
        with self.lock:
            sources = self.update()
            sessions: dict[str, list[tuple[str, SessionLog]]] = {}
            for name, index in self.index.items():
                for sid, record in index.sessions.items():
                    sessions.setdefault(sid, []).append((name, record))
            items = [self.summarize(sid, records, sid in active) for sid, records in sessions.items()]
        items.sort(key=lambda item: (item["updated"], item["session"]), reverse=True)
        end = offset + SESSIONS_PER_PAGE
        return dict(items=items[offset:end], next_offset=end if end < len(items) else None,
                    total=len(items), sources=sources)

    @staticmethod
    def summarize(sid: str, entries: list[tuple[str, SessionLog]], active: bool) -> dict:
        ordered = sorted(entries, key=lambda pair: pair[1].updated)
        fields = {}
        for _, record in ordered:
            fields.update(record.fields)
        phase_record = max((record for _, record in entries), key=lambda record: record.phase_at)
        phase = phase_record.phase
        if phase == "transferring" and not active:
            phase = "incomplete"
        return {**fields, "session": sid, "phase": phase,
                "started": min(record.started for _, record in entries), "updated": ordered[-1][1].updated,
                "retransmissions": sum(record.retransmissions for _, record in entries),
                "logs": [name for name, _ in reversed(ordered)]}

    def page(self, name: str, sid: str, offset: int | None) -> dict:
        if not LOG_NAME.fullmatch(name) or (sid and not valid_token(sid)):
            raise ValueError("日志或会话标识无效")
        path = self.directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("找不到日志文件")
        if sid and offset is None:
            with self.lock:
                # The list is usually already indexed. Extend only this log for a direct detail request.
                info = path.stat()
                index = self.index.get(name)
                if index is None or index.identity != info.st_ino or index.cursor > info.st_size:
                    index = self.index[name] = LogIndex(info.st_ino)
                if index.cursor < info.st_size:
                    index.extend(path, info.st_size)
                if sid not in index.sessions:
                    return dict(rows=[], next_offset=None)
                offset = index.sessions[sid].first
        return self.read_page(path, sid, offset or 0)

    @staticmethod
    def read_page(path: Path, sid: str, offset: int) -> dict:
        rows = []
        with path.open("rb") as stream:
            # Read a fixed snapshot, leaving any line currently being appended for a later request.
            length = path.stat().st_size
            if offset and offset < length:
                stream.seek(offset - 1)
                if stream.read(1) != b"\n":
                    raise ValueError("日志翻页位置已失效")
            stream.seek(offset)
            last = offset
            while last < length and last - offset < SCAN_PER_PAGE and len(rows) < EVENTS_PER_PAGE:
                line = stream.readline(length - last)
                if not line.endswith(b"\n"):
                    break
                last += len(line)
                row = decode_row(line)
                if row is None:
                    continue
                session = row.get("session")
                if not sid or session == sid or (not session and path.name.startswith("send-")):
                    rows.append(row)
            more = last < length and (len(rows) == EVENTS_PER_PAGE or last - offset >= SCAN_PER_PAGE)
        return dict(rows=rows, next_offset=last if more else None)
