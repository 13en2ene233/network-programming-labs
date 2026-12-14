"""不可覆盖的原始响应与逐请求 JSONL 证据。数据库适配器可复用 record 回调。"""
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from uuid import uuid4


def new_run_id():
    return datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_') + uuid4().hex[:8]


class FileEvidence:
    def __init__(self, root: Path, run_id: str):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', run_id):
            raise ValueError('非法采集任务编号')
        self.run_id = run_id
        self.directory = root / run_id
        self.directory.mkdir(parents=True, exist_ok=False)
        self.log_path = self.directory / 'requests.jsonl'

    def record(self, attempt):
        if attempt.success:
            path = self.directory / f'page_{attempt.page:04d}.json'
            with path.open('xb') as stream:
                stream.write(attempt.body)
            attempt.raw_file_path = str(path.resolve())
        event = asdict(attempt)
        event.pop('body')
        event['collection_run_id'] = self.run_id
        with self.log_path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + '\n')

    def progress(self, state):
        value = {'collection_run_id': self.run_id, **state}
        path = self.directory / 'run.json'
        temp = self.directory / 'run.json.tmp'
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
        temp.replace(path)
