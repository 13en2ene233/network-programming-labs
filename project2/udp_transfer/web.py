from __future__ import annotations

import errno
import json
import shutil
import socket
import threading
import time
import uuid
import webbrowser
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, urlsplit

from .events import Events
from .faults import WeakLink
from .protocol import MAX_FILE_SIZE, MAX_WINDOW, Paused, TransferError, valid_token, validate_name, write_json
from .receiver import Receiver
from .sender import DEFAULT_PORT, Options, endpoint, send_file
from .web_history import WebHistory
from .web_trace import WebTrace

ASSETS = Path(__file__).with_name("web_assets")
ASSET_FILES = {
    "/": ("index.html", "text/html"), "/styles.css": ("styles.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"), "/history.js": ("history.js", "text/javascript"),
    "/trace.js": ("trace.js", "text/javascript"),
}
PHASES = {
    "listening": "listening", "hashing": "hashing", "accepted": "transferring",
    "verification_started": "verifying", "complete": "complete", "paused": "paused",
    "failed": "failed", "receiver_stopped": "stopped",
}
TIMELINE = {"listening", "accepted", "drop", "retransmit", "paused", "complete", "verified", "failed", "request_error"}
FIELDS = ("session", "total", "confirmed", "retransmissions", "resume_chunk", "elapsed_s",
          "throughput_mib_s", "sha256", "receiver_sha256", "expected_sha256", "ack", "window", "output", "ok",
          "rto_mode", "current_rto_ms", "srtt_ms")


class Job:
    def __init__(self, role: str, log_directory: Path):
        self.role = role
        self.logs = log_directory
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.data = {"phase": "idle", "busy": False}
        self.timeline = deque(maxlen=36)
        self.trace = WebTrace()

    def snapshot(self) -> dict:
        with self.lock:
            return {**self.data, "timeline": list(self.timeline), "trace": self.trace.snapshot()}

    def start(self, work) -> None:
        with self.lock:
            if self.data["busy"]:
                raise TransferError("已有任务正在运行")
            self.stop = threading.Event()
            log = self.logs / f"{self.role}-{uuid.uuid4().hex[:12]}.jsonl"
            self.data = {"phase": "starting", "busy": True, "log": log.name, "last_started": time.time()}
            self.timeline.clear()
            self.trace = WebTrace()
            self.thread = threading.Thread(target=self.run, args=(work, log), daemon=True)
            self.thread.start()

    def halt(self) -> None:
        with self.lock:
            if self.data["busy"]:
                self.data["phase"] = "stopping"
                self.stop.set()

    def run(self, work, log: Path) -> None:
        try:
            with Events(self.role, log, self.observe) as events:
                try:
                    work(events, self.stop)
                except Paused as exc:
                    events.emit("paused", message=str(exc))
                except (ValueError, OSError, TransferError) as exc:
                    events.emit("failed", message=str(exc))
        except OSError as exc:
            self.observe({"event": "failed", "message": str(exc), "unix_s": time.time()})
        finally:
            with self.lock:
                self.data["busy"] = False

    def observe(self, row: dict) -> None:
        event = row["event"]
        with self.lock:
            self.trace.observe(row)
            if event in PHASES:
                self.data["phase"] = PHASES[event]
            if event == "accepted":
                for key in ("sha256", "expected_sha256", "ok", "output", "message"):
                    self.data.pop(key, None)
                self.data.update(resume_chunk=row["offset"], ack=row["offset"], last_started=row["unix_s"])
            if event == "listening":
                self.data["address"] = f"{row['host']}:{row['port']}"
            if event == "verified":
                self.data["phase"] = "complete" if row["ok"] else "failed"
            if event in ("accepted", "progress", "receive_progress", "complete", "verified", "rto_update"):
                self.data.update({key: row[key] for key in FIELDS if key in row})
            if event in ("failed", "request_error", "paused") and "message" in row:
                self.data["message"] = row["message"]
            if event in TIMELINE and (event != "drop" or row.get("kind") == "DATA"):
                self.timeline.append({key: row[key] for key in (
                    "event", "unix_s", "session", "seq", "direction", "attempt", "offset", "message", "ok"
                ) if key in row})


def integer(data: dict, key: str, label: str, default: int, low: int, high: int) -> int:
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{label}须在 {low}–{high} 范围内")
    return value


class WebTransfer:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.output = self.directory / "received"
        self.uploads = self.directory / "uploads"
        self.selection = self.directory / "selection.json"
        self.upload_lock = threading.Lock()
        self.sender = Job("send", self.directory / "logs")
        self.receiver = Job("receive", self.directory / "logs")
        self.history = WebHistory(self.directory / "logs")

    def selected(self) -> dict | None:
        if not self.selection.is_file():
            return None
        entry = json.loads(self.selection.read_text(encoding="utf-8"))
        if not valid_token(entry["id"]):
            return None
        validate_name(entry["name"])
        path = self.uploads / entry["id"] / entry["name"]
        return entry if path.is_file() else None

    def upload(self, name: str, length: int, stream) -> dict:
        validate_name(name)
        if not self.upload_lock.acquire(blocking=False):
            raise TransferError("已有文件正在上传")
        try:
            if self.sender.snapshot()["busy"]:
                raise TransferError("请先停止当前发送，再选择文件")
            token = uuid.uuid4().hex
            folder = self.uploads / token
            folder.mkdir(parents=True)
            path = folder / name
            remaining = length
            try:
                with path.open("xb") as target:
                    while remaining:
                        block = stream.read(min(remaining, 1024 * 1024))
                        if not block:
                            raise TransferError("文件上传中断，请重新选择")
                        target.write(block)
                        remaining -= len(block)
                entry = dict(id=token, name=name, size=length)
                write_json(self.selection, entry)
            except BaseException:
                path.unlink(missing_ok=True)
                folder.rmdir()
                raise
            return entry
        finally:
            self.upload_lock.release()

    def send(self, data: dict, resume: bool) -> None:
        if not self.upload_lock.acquire(blocking=False):
            raise TransferError("请等待文件上传完成")
        try:
            entry = self.selected()
            if entry is None or data.get("file_id") != entry["id"]:
                raise TransferError("没有可用的源文件，请重新选择")
            host = data.get("host", "127.0.0.1")
            if not isinstance(host, str):
                raise ValueError("接收地址须为 IPv4 地址或主机名")
            port = integer(data, "port", "接收端口", DEFAULT_PORT, 1, 65535)
            window = integer(data, "window", "发送窗口", 16, 1, MAX_WINDOW)
            rto = integer(data, "rto_ms", "RTO", 300, 30, 10000)
            mode = data.get("rto_mode", "fixed")
            if mode not in ("fixed", "adaptive"):
                raise ValueError("RTO 模式须为固定或自适应")
            delay = integer(data, "delay_ms", "延迟", 0, 0, 5000)
            seed = integer(data, "seed", "种子", 42, -(2**31), 2**31 - 1)
            rates = [data.get(name, 0) for name in ("loss", "reorder", "duplicate")]
            if any(type(rate) not in (float, int) for rate in rates):
                raise ValueError("弱网概率须为数字")
            weak = WeakLink(rates[0], delay, rates[1], rates[2], seed)
            path = self.uploads / entry["id"] / entry["name"]
            options = Options(window, rto, self.directory / "send-state", resume, adaptive_rto=mode == "adaptive")
            self.sender.start(lambda events, stop: send_file(path, endpoint(host, port), options, weak, events, stop))
        finally:
            self.upload_lock.release()

    def listen(self, data: dict) -> None:
        host = data.get("bind", "127.0.0.1")
        if host not in ("127.0.0.1", "0.0.0.0"):
            raise ValueError("请选择本机或局域网监听")
        port = integer(data, "port", "监听端口", DEFAULT_PORT, 1, 65535)
        window = integer(data, "window", "接收窗口", MAX_WINDOW, 1, MAX_WINDOW)
        self.receiver.start(lambda events, stop: Receiver(self.output, window, events).serve((host, port), stop))

    def state(self) -> dict:
        return {"file": self.selected(), "send": self.sender.snapshot(), "receive": self.receiver.snapshot(),
                "output_directory": str(self.output)}

    def history_page(self, offset: int) -> dict:
        active = set()
        for job in (self.sender, self.receiver):
            data = job.snapshot()
            if data["busy"] and data.get("session"):
                active.add(data["session"])
        return self.history.list(offset, active)

    def close(self) -> None:
        for job in (self.sender, self.receiver):
            job.halt()
        for job in (self.sender, self.receiver):
            if job.thread is not None:
                job.thread.join(timeout=2)


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")

    def __init__(self, port: int, app: WebTransfer):
        # Keep the frontend and API on the same release for this process.
        self.assets = {route: ((ASSETS / name).read_bytes(), mime + "; charset=utf-8")
                       for route, (name, mime) in ASSET_FILES.items()}
        super().__init__(("127.0.0.1", port), Handler)
        self.app = app
        actual = self.server_address[1]
        self.hosts = {f"127.0.0.1:{actual}", f"localhost:{actual}"}

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server: LocalServer

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *_args) -> None:
        pass

    def respond(self, status: int, content: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(content)

    def json_response(self, data: dict, status: int = HTTPStatus.OK) -> None:
        self.respond(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def check_host(self) -> bool:
        if self.headers.get("Host") in self.server.hosts:
            return True
        self.json_response({"error": "请通过本机地址打开网页端"}, HTTPStatus.FORBIDDEN)
        return False

    def size(self, limit: int) -> int:
        value = self.headers.get("Content-Length", "")
        if not value.isascii() or not value.isdecimal() or len(value) > 12:
            raise ValueError("请求长度无效")
        if int(value) > limit:
            raise ValueError("请求大小超过上限")
        return int(value)

    def do_GET(self) -> None:
        if not self.check_host():
            return
        request = urlsplit(self.path)
        try:
            if request.path in self.server.assets:
                self.respond(HTTPStatus.OK, *self.server.assets[request.path])
            elif request.path == "/api/state":
                self.json_response(self.server.app.state())
            elif request.path in ("/api/history", "/api/log"):
                params = dict(parse_qsl(request.query, max_num_fields=8))
                offset = params.get("offset")
                if offset is not None and (not offset.isascii() or not offset.isdecimal() or len(offset) > 15):
                    raise ValueError("日志翻页位置无效")
                if request.path == "/api/history":
                    self.json_response(self.server.app.history_page(int(offset or 0)))
                else:
                    self.json_response(self.server.app.history.page(
                        params.get("file", ""), params.get("session", ""), int(offset) if offset is not None else None))
            elif request.path == "/api/download":
                self.download(parse_qs(request.query).get("name", [""])[0])
            else:
                self.json_response({"error": "找不到此页面"}, HTTPStatus.NOT_FOUND)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, ValueError) as exc:
            self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    def download(self, name: str) -> None:
        app = self.server.app
        verified = app.receiver.snapshot()
        if not verified.get("ok") or name != verified.get("output"):
            self.json_response({"error": "暂无可下载的已校验文件"}, HTTPStatus.NOT_FOUND)
            return
        path = (app.output / name).resolve()
        if path.parent != app.output.resolve() or not path.is_file():
            self.json_response({"error": "文件已移走"}, HTTPStatus.NOT_FOUND)
            return
        with path.open("rb") as source:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(path.stat().st_size))
            self.send_header("Content-Disposition", "attachment; filename*=UTF-8''" + quote(name, safe=""))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            shutil.copyfileobj(source, self.wfile)

    def do_POST(self) -> None:
        if not self.check_host():
            return
        origin = self.headers.get("Origin")
        if self.headers.get("X-Project2") != "1" or (origin and origin != f"http://{self.headers.get('Host')}"):
            self.json_response({"error": "只接受来自本地页面的操作"}, HTTPStatus.FORBIDDEN)
            return
        app = self.server.app
        request = urlsplit(self.path)
        try:
            if request.path == "/api/upload":
                name = parse_qs(request.query).get("name", [""])[0]
                self.json_response(app.upload(name, self.size(MAX_FILE_SIZE), self.rfile), HTTPStatus.CREATED)
                return
            raw = self.rfile.read(self.size(8192))
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError("请求格式错误")
            if request.path == "/api/listen":
                app.listen(data)
            elif request.path == "/api/stop-listening":
                app.receiver.halt()
            elif request.path in ("/api/send", "/api/resume"):
                app.send(data, request.path == "/api/resume")
            elif request.path == "/api/pause":
                app.sender.halt()
            else:
                self.json_response({"error": "找不到此操作"}, HTTPStatus.NOT_FOUND)
                return
            self.json_response({"ok": True})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (TypeError, ValueError, OSError, TransferError) as exc:
            self.json_response({"error": str(exc)}, HTTPStatus.BAD_REQUEST)


def serve(port: int, directory: Path, open_browser: bool) -> None:
    app = WebTransfer(directory)
    try:
        server = LocalServer(port, app)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in (10013, 10048):
            raise TransferError(f"网页端口 {port} 被占用或不可用。请停止旧网页服务，再运行 Start-Web.cmd。") from exc
        raise
    with server:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        print(f"Project 2 网页端 · {url}", flush=True)
        try:
            if open_browser:
                webbrowser.open(url)
            server.serve_forever()
        finally:
            app.close()
