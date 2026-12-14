"""Bounded off-thread JSONL logging. Credentials never enter event fields."""
import json
import queue
import threading
import time
from pathlib import Path
from uuid import uuid4


class EventLog:
    def __init__(self, directory: Path):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / f'events-{time.strftime("%Y%m%d-%H%M%S")}-{uuid4().hex[:6]}.jsonl'
        self.queue = queue.Queue(maxsize=32768)
        self.dropped = 0
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def emit(self, event: str, **fields):
        record = {'time': time.time(), 'monotonic': time.monotonic(), 'event': event, **fields}
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            self.dropped += 1

    def _write(self):
        with self.path.open('a', encoding='utf-8', buffering=1) as handle:
            while True:
                item = self.queue.get()
                if item is None:
                    break
                handle.write(json.dumps(item, ensure_ascii=False) + '\n')

    def close(self):
        self.queue.put(None)
        self.thread.join(timeout=5)
