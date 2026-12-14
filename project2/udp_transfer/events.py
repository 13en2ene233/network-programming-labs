from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path

Observer = Callable[[dict], None]


class Events:
    def __init__(self, role: str, log: Path | None = None, observer: Observer | None = None):
        self.role = role
        self.observer = observer
        self.lock = threading.Lock()
        if log is not None:
            log.parent.mkdir(parents=True, exist_ok=True)
        self.stream = log.open("a", encoding="utf-8", buffering=1) if log is not None else None

    def emit(self, event: str, **fields: object) -> None:
        row = {"unix_s": time.time(), "role": self.role, "event": event, **fields}
        if self.stream is not None:
            with self.lock:
                self.stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
        if self.observer is not None:
            self.observer(row)

    def __enter__(self) -> Events:
        return self

    def __exit__(self, *_exc: object) -> None:
        if self.stream is not None:
            self.stream.close()
