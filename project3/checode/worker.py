import argparse
import hashlib
import json
import multiprocessing as mp
import os
import tempfile
import time
import uuid
from pathlib import Path

import httpx

from .processors import child_entry


def log(label, kind, **fields):
    print(json.dumps({'at': time.time(), 'worker': label, 'kind': kind, **fields}, ensure_ascii=False), flush=True)


def serve(url, key, label, delay=0, heartbeat=5):
    worker = label + '-' + uuid.uuid4().hex[:10]
    with httpx.Client(base_url=url, headers={'Authorization': 'Bearer ' + key}, timeout=8, trust_env=False) as client:
        backoff = 1
        while True:
            try:
                response = client.post('/internal/claim', json={'worker': worker, 'label': label})
                response.raise_for_status()
                lease_seconds = response.json()['lease_seconds']
                task = response.json()['task']
                backoff = 1
                if not task:
                    time.sleep(1)
                    continue
                log(label, 'CLAIMED', task_id=task['id'], attempt=task['attempt'])
                process_task(client, worker, label, task, delay, min(heartbeat, lease_seconds / 3), lease_seconds)
            except (httpx.HTTPError, OSError, ValueError) as exc:
                log(label, 'CONNECTION_RETRY', reason=str(exc)[:200])
                time.sleep(backoff)
                backoff = min(backoff * 2, 5)


def download_input(client, prefix, credentials, task, input_path, heartbeat):
    digest = hashlib.sha256()
    total = 0
    next_heartbeat = time.monotonic()
    with client.stream('POST', prefix + '/input', json=credentials) as response:
        if response.status_code == 409:
            return False
        response.raise_for_status()
        with input_path.open('wb') as output:
            for chunk in response.iter_bytes(1024 * 1024):
                total += len(chunk)
                if total > 2 * 1024 * 1024 * 1024:
                    raise ValueError('输入 ZIP 超过 2 GB')
                output.write(chunk)
                digest.update(chunk)
                if time.monotonic() >= next_heartbeat:
                    reply = client.post(prefix + '/heartbeat', json={**credentials,
                        'progress': {'stage': f'下载项目 {total / 1024 / 1024:.1f} MB', 'done': 0, 'total': 0}})
                    if reply.status_code == 409:
                        return False
                    reply.raise_for_status()
                    next_heartbeat = time.monotonic() + heartbeat
    if digest.hexdigest() != task['input_hash']:
        raise ValueError('输入摘要不一致')
    return True


def process_task(client, worker, label, task, delay, heartbeat, lease_seconds):
    credentials = {'worker': worker, 'attempt': task['attempt'], 'token': task['lease_token']}
    prefix = '/internal/tasks/' + task['id']
    child = None
    with tempfile.TemporaryDirectory(prefix='checode-worker-') as directory:
        work = Path(directory)
        input_path, output_path, progress_path = work / 'input.zip', work / 'output.json', work / 'progress.json'
        try:
            if not download_input(client, prefix, credentials, task, input_path, heartbeat):
                return
            child = mp.get_context('spawn').Process(target=child_entry, args=(
                str(input_path), json.loads(task['types']), json.loads(task['rules']),
                str(output_path), str(progress_path), delay))
            child.start()
            started = time.monotonic()
            last_renewal, next_heartbeat = started, started
            outcome = None
            while True:
                now = time.monotonic()
                if now >= next_heartbeat:
                    progress = {'stage': '准备检查', 'done': 0, 'total': 0}
                    if progress_path.exists():
                        try: progress = json.loads(progress_path.read_text(encoding='utf-8'))
                        except (OSError, ValueError): pass
                    try:
                        reply = client.post(prefix + '/heartbeat', json={**credentials, 'progress': progress})
                        if reply.status_code == 409:
                            log(label, 'LEASE_LOST', task_id=task['id'], attempt=task['attempt'])
                            return
                        reply.raise_for_status()
                        last_renewal = time.monotonic()
                    except httpx.HTTPError:
                        if time.monotonic() - last_renewal >= lease_seconds:
                            log(label, 'LEASE_UNCONFIRMED', task_id=task['id'])
                            return
                    next_heartbeat = time.monotonic() + heartbeat
                if outcome is None:
                    if now - started > 600:
                        outcome = {'error': '单轮执行超过 600 秒', 'retryable': True}
                        if child.is_alive(): child.terminate()
                        child.join(5)
                    elif not child.is_alive():
                        child.join()
                        outcome = json.loads(output_path.read_text(encoding='utf-8')) if output_path.exists() else {'error': '检查子进程异常退出', 'retryable': True}
                if outcome is not None:
                    if len(json.dumps(outcome, ensure_ascii=False).encode()) > 120 * 1024 * 1024:
                        outcome = {'error': '报告内容超过 120 MB，无法发布，请缩小项目后重新提交', 'retryable': False}
                    try:
                        reply = client.post(prefix + '/finish', json={**credentials, **outcome})
                        if reply.status_code == 409:
                            log(label, 'RESULT_REJECTED', task_id=task['id'], attempt=task['attempt'])
                            return
                        reply.raise_for_status()
                        log(label, 'FINISHED', task_id=task['id'], attempt=task['attempt'], **reply.json())
                        return
                    except httpx.HTTPError:
                        # Keep the same immutable result, credentials and attempt on retry.
                        time.sleep(.5)
                time.sleep(.15)
        finally:
            if child and child.is_alive():
                child.terminate()
                child.join(5)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://127.0.0.1:8103')
    parser.add_argument('--data', default=str(Path(__file__).resolve().parents[1] / 'data'))
    parser.add_argument('--label', default='Worker-A')
    parser.add_argument('--experiment-delay', type=float, default=0, help='明确标注的实验延迟，正常运行保持 0')
    args = parser.parse_args()
    key = os.environ.get('CHECODE_WORKER_KEY') or json.loads((Path(args.data) / 'keys.json').read_text())['worker']
    serve(args.url, key, args.label, args.experiment_delay)


if __name__ == '__main__':
    main()
