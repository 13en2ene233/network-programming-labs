import argparse
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description='Checode 局域网启动器')
    parser.add_argument('--port', type=int, default=8103)
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args()
    os.chdir(ROOT)
    with socket.socket() as probe:
        try: probe.bind((args.host, args.port))
        except OSError as exc:
            print(f'无法绑定 {args.host}:{args.port}：{exc}。请检查端口占用或系统保留端口，未关闭其他进程。')
            return 1
    logs = ROOT / 'logs' / ('live-' + time.strftime('%Y%m%d-%H%M%S'))
    logs.mkdir(parents=True, exist_ok=True)
    runtime = ROOT / 'data'
    runtime.mkdir(exist_ok=True)
    stop_file = runtime / 'stop.request'
    stop_file.unlink(missing_ok=True)
    processes, streams = [], []
    def launch(arguments, name):
        stream = (logs / (name + '.jsonl')).open('w', encoding='utf-8')
        streams.append(stream)
        env = {**os.environ, 'PYTHONIOENCODING': 'utf-8', 'CHECODE_DATA': str(ROOT / 'data')}
        process = subprocess.Popen([sys.executable, *arguments], cwd=ROOT, env=env, stdout=stream, stderr=stream)
        processes.append(process)
        return process
    try:
        coordinator = launch(['-m', 'uvicorn', 'checode.server:create_app', '--factory', '--host', args.host, '--port', str(args.port)], 'coordinator')
        url = f'http://127.0.0.1:{args.port}'
        with httpx.Client(trust_env=False, timeout=1) as client:
            for _ in range(60):
                if coordinator.poll() is not None: raise RuntimeError('协调器启动失败，请查看日志')
                try:
                    if client.get(url + '/api/health').status_code == 200: break
                except httpx.HTTPError: pass
                time.sleep(.25)
            else: raise RuntimeError('协调器启动超时')
        for label in ('Worker-A', 'Worker-B'):
            launch(['-m', 'checode.worker', '--url', url, '--label', label], label)
        print('Checode 已启动：' + url, flush=True)
        for ip in sorted(set(socket.gethostbyname_ex(socket.gethostname())[2])):
            if not ip.startswith(('127.', '169.254.')): print(f'局域网候选地址：http://{ip}:{args.port}（选择有默认网关的实际网卡地址）', flush=True)
        print('管理凭据保存在 data/keys.json 的 admin 字段。不要把此文件交给普通用户。', flush=True)
        print('按 Ctrl+C 停止本次启动的三个服务。日志：' + str(logs), flush=True)
        print('未自动修改 Windows 防火墙；跨设备访问需在专用网络允许此 Python 服务。', flush=True)
        if args.open:
            import webbrowser
            webbrowser.open(url)
        warned = set()
        while coordinator.poll() is None and not stop_file.exists():
            for process in processes[1:]:
                if process.poll() is not None and process.pid not in warned:
                    warned.add(process.pid)
                    print(f'Worker 进程 {process.pid} 已退出；剩余 Worker 将在租约到期后接手。', flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else: process.terminate()
        for process in processes:
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill()
        for stream in streams: stream.close()
        stop_file.unlink(missing_ok=True)


if __name__ == '__main__':
    raise SystemExit(main())
