"""Local worker identity and append-only execution evidence; no network access."""
import ctypes
import json
import os
import uuid
from pathlib import Path
from datetime import datetime, timezone


def worker_identity(pid=None):
    pid = pid or os.getpid()
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        return {'pid': pid, 'created': 'unknown'}  # Conservative: reused PID blocks recovery.
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        if ctypes.get_last_error() == 87:
            return None
        raise RuntimeError('无法确认旧进程状态，禁止恢复')
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            raise RuntimeError('无法读取旧进程身份，禁止恢复')
        return {'pid': pid, 'created': (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime}
    finally:
        kernel.CloseHandle(handle)


def worker_is_alive(identity):
    if not identity:
        raise ValueError('没有旧进程身份记录，不能自动判定进程已经退出')
    current = worker_identity(identity['pid'])
    return current is not None and current == identity


def begin_execution(out):
    """Archive prior results byte-for-byte before updating the current summary."""
    out = Path(out)
    execution_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S') + '_' + uuid.uuid4().hex[:8]
    directory = out / 'executions' / execution_id
    directory.mkdir(parents=True, exist_ok=False)
    for name in ('stage-checkpoints.json', 'stage-result.json', 'stage-idempotency.json', 'stage-execution-error.json'):
        old = out / name
        if old.exists():
            with (directory / ('prior-' + name)).open('xb') as stream:
                stream.write(old.read_bytes())
    checkpoints = out / 'stage-checkpoints.json'
    return execution_id, directory, json.loads(checkpoints.read_text(encoding='utf-8')) if checkpoints.exists() else []


def write_execution(directory, name, value):
    with (directory / name).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, default=str)
