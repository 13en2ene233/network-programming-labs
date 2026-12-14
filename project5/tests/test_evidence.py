import hashlib
import json
from pathlib import Path
import pytest


def test_raw_bytes_and_all_attempts_are_preserved(tmp_path):
    from backend.services.evidence import FileEvidence
    from backend.services.collector import RequestAttempt
    store = FileEvidence(tmp_path, 'test-run')
    body = b'{"page": 1, "data": []}'
    attempt = RequestAttempt(1, 'http://source/jobs?page=1', '2026-09-10T00:00:00+00:00',
        200, 12.5, len(body), 0, hashlib.sha256(body).hexdigest(), True, None, 0, False, body=body)
    store.record(attempt)
    raw = Path(attempt.raw_file_path)
    assert raw.read_bytes() == body
    saved = json.loads(store.log_path.read_text(encoding='utf-8').splitlines()[0])
    assert saved['response_hash'] == hashlib.sha256(raw.read_bytes()).hexdigest()
    assert saved['collection_run_id'] == 'test-run'
    assert 'body' not in saved
    with pytest.raises(FileExistsError):
        store.record(attempt)
    with pytest.raises(FileExistsError):
        FileEvidence(tmp_path, 'test-run')


def test_run_id_cannot_escape_directory(tmp_path):
    from backend.services.evidence import FileEvidence
    with pytest.raises(ValueError):
        FileEvidence(tmp_path, '../outside')
