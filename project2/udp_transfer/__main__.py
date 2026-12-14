from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

from .events import Events
from .faults import DropRule, Proxy, WeakLink
from .protocol import Paused, TransferError
from .receiver import Receiver
from .sender import DEFAULT_PORT, STATE_DIR, Options, endpoint, send_file


def weak_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--loss", type=float, default=0, help="丢包百分比")
    parser.add_argument("--delay-ms", type=int, default=0, help="基础单向延迟，单位毫秒")
    parser.add_argument("--reorder", type=float, default=0, help="额外延迟以制造乱序的百分比")
    parser.add_argument("--duplicate", type=float, default=0, help="重复包百分比")
    parser.add_argument("--seed", type=int, default=42, help="弱网随机种子")


def weak_config(args: argparse.Namespace) -> WeakLink:
    return WeakLink(args.loss, args.delay_ms, args.reorder, args.duplicate, args.seed)


def listen_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("监听端口须为 0–65535 之间的整数") from exc
    if not 0 <= port <= 65535:
        raise argparse.ArgumentTypeError("监听端口须为 0–65535 之间的整数")
    return port


def parser() -> argparse.ArgumentParser:
    main = argparse.ArgumentParser(description="Project 2 · 弱网 UDP 文件回传")
    commands = main.add_subparsers(dest="command", required=True)
    receive = commands.add_parser("receive", help="启动 UDP 接收端")
    receive.add_argument("--bind", default="127.0.0.1")
    receive.add_argument("--port", type=listen_port, default=DEFAULT_PORT)
    receive.add_argument("--output", type=Path, default=Path("received"))
    receive.add_argument("--window", type=int, default=64)
    receive.add_argument("--log", type=Path)
    send = commands.add_parser("send", help="发送或续传文件")
    send.add_argument("--host", default="127.0.0.1")
    send.add_argument("--port", type=int, default=DEFAULT_PORT)
    send.add_argument("--file", type=Path, required=True)
    send.add_argument("--window", type=int, default=16)
    send.add_argument("--rto-ms", type=int, default=300, help="固定超时或自适应模式的初始超时")
    send.add_argument("--adaptive-rto", action="store_true", help="按数据确认的 RTT 调整重传超时")
    send.add_argument("--resume", action="store_true")
    send.add_argument("--state-dir", type=Path, default=STATE_DIR)
    send.add_argument("--via-host", default="127.0.0.1")
    send.add_argument("--via-port", type=int, help="使用独立故障注入进程的监听端口")
    send.add_argument("--log", type=Path)
    weak_args(send)
    proxy = commands.add_parser("proxy", help="启动独立双向 UDP 故障注入器")
    proxy.add_argument("--bind", default="127.0.0.1")
    proxy.add_argument("--port", type=listen_port, default=0)
    proxy.add_argument("--host", default="127.0.0.1")
    proxy.add_argument("--target-port", type=int, default=DEFAULT_PORT)
    proxy.add_argument("--drop", type=DropRule.parse, action="append", default=[], metavar="方向:类型:序号:次数")
    proxy.add_argument("--log", type=Path)
    weak_args(proxy)
    gui = commands.add_parser("gui", help="打开 Windows 桌面界面")
    gui.add_argument("role", choices=("send", "receive"))
    web = commands.add_parser("web", help="启动本地网页端")
    web.add_argument("--port", type=listen_port, default=8972)
    web.add_argument("--data-dir", type=Path, default=Path(".web-data"))
    web.add_argument("--open", action="store_true", help="启动后打开浏览器")
    return main


class Console:
    def __init__(self) -> None:
        self.next_update = 0.0

    def __call__(self, row: dict) -> None:
        event = row["event"]
        if event in ("listening", "proxy_listening"):
            print(f"监听 {row['host']}:{row['port']}", flush=True)
        elif event == "accepted":
            print(f"会话 {row['session'][:8]} · 窗口 {row['window']} · 从分片 {row['offset']} 开始", flush=True)
        elif event in ("progress", "receive_progress") and time.monotonic() >= self.next_update:
            self.next_update = time.monotonic() + 0.5
            adaptive = f" · RTO {row['current_rto_ms']:g} ms" if row.get("rto_mode") == "adaptive" else ""
            print(f"已确认 {row['confirmed']:,} / {row['total']:,} 字节{adaptive}", file=sys.stderr, flush=True)
        elif event == "verified":
            label = "一致" if row["ok"] else "不一致"
            print(f"SHA-256 {label} · {row['sha256']} · {row['output']}", flush=True)
        elif event in ("request_error", "bad_packet"):
            print(row["message"], file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    stop = threading.Event()
    try:
        if args.command == "gui":
            from .gui import launch
            launch(args.role)
            return 0
        if args.command == "web":
            from .web import serve
            serve(args.port, args.data_dir, args.open)
            return 0
        with Events(args.command, args.log, Console()) as events:
            try:
                if args.command == "receive":
                    Receiver(args.output, args.window, events).serve((args.bind, args.port), stop)
                elif args.command == "proxy":
                    target = endpoint(args.host, args.target_port)
                    with Proxy((args.bind, args.port), target, weak_config(args), events, tuple(args.drop)) as proxy:
                        proxy.serve(stop)
                else:
                    target = endpoint(args.host, args.port)
                    via = endpoint(args.via_host, args.via_port) if args.via_port is not None else None
                    options = Options(args.window, args.rto_ms, args.state_dir, args.resume, args.adaptive_rto)
                    result = send_file(args.file, target, options, weak_config(args), events, stop, via)
                    print("RESULT " + json.dumps(result, ensure_ascii=False), flush=True)
            except KeyboardInterrupt:
                events.emit("interrupted", message="进程由用户中止")
                raise
            except (OSError, ValueError, TransferError) as exc:
                events.emit("failed", message=str(exc))
                raise
    except KeyboardInterrupt:
        print("已停止。发送端可以用 --resume 恢复。", file=sys.stderr)
        return 130
    except Paused as exc:
        print(exc, file=sys.stderr)
        return 130
    except (OSError, ValueError, TransferError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
