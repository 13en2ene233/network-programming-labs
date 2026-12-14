from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from uuid import uuid4

from .events import Events
from .faults import WeakLink
from .protocol import Paused, TransferError
from .receiver import Receiver
from .sender import DEFAULT_PORT, Options, endpoint, send_file


class Window:
    def __init__(self, root: tk.Tk, role: str, directory: Path):
        self.root, self.role, self.directory = root, role, directory
        self.inbox: queue.SimpleQueue[dict] = queue.SimpleQueue()
        self.worker: threading.Thread | None = None
        self.stop = threading.Event()
        self.closing = False
        self.next_progress = 0.0
        self.editable: list[ttk.Widget] = []
        self.fields: dict[str, tk.StringVar] = {}
        self.status = tk.StringVar(value="先填写连接信息，再开始。")
        self.progress = tk.DoubleVar(value=0)
        self.count = tk.StringVar(value="0 B")
        self.details = tk.StringVar()
        self.log_label = tk.StringVar()
        self.rto_label = tk.StringVar()

        title = "发送端" if role == "send" else "接收端"
        root.title(f"弱网文件回传 · {title}")
        root.minsize(590, 480 if role == "send" else 360)
        root.columnconfigure(0, weight=1)
        style = ttk.Style(root)
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 19, "bold"))
        style.configure("Status.TLabel", font=("Microsoft YaHei UI", 10, "bold"))
        frame = ttk.Frame(root, padding=(24, 19, 24, 20))
        frame.grid(sticky="nsew")
        frame.columnconfigure(1, weight=1)
        ttk.Label(frame, text=title, style="Title.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))
        if role == "send":
            self.field(frame, 1, "host", "接收地址", "127.0.0.1")
            self.field(frame, 2, "port", "接收端口", str(DEFAULT_PORT))
            self.field(frame, 3, "file", "源文件", "", self.pick_file)
            settings = ttk.LabelFrame(frame, text="弱网与窗口", padding=(9, 5, 9, 5))
            settings.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(8, 6))
            for index, (name, label, default) in enumerate((
                ("loss", "丢包 %", "0"), ("delay_ms", "延迟 ms", "0"),
                ("reorder", "乱序 %", "0"), ("duplicate", "重复 %", "0"),
                ("window", "发送窗口", "16"), ("rto_ms", "初始 RTO ms", "300"), ("seed", "种子", "42"),
            )):
                row, column = divmod(index, 4)
                value = self.fields[name] = tk.StringVar(value=default)
                ttk.Label(settings, text=label).grid(row=row, column=column * 2, sticky="w", padx=(0, 3), pady=3)
                entry = ttk.Entry(settings, textvariable=value, width=6)
                entry.grid(row=row, column=column * 2 + 1, sticky="w", padx=(0, 9), pady=3)
                self.editable.append(entry)
            self.adaptive_rto = tk.BooleanVar(value=False)
            adaptive = ttk.Checkbutton(settings, text="自适应 RTO", variable=self.adaptive_rto)
            adaptive.grid(row=2, column=0, columnspan=3, sticky="w", pady=(3, 0))
            self.editable.append(adaptive)
            ttk.Label(settings, textvariable=self.rto_label).grid(row=2, column=3, columnspan=5, sticky="w")
            self.actions(frame, "开始发送", "暂停发送")
            self.resume_button = ttk.Button(self.buttons, text="恢复发送", command=lambda: self.begin(True))
            self.resume_button.pack(side="left", padx=(8, 0))
        else:
            self.field(frame, 1, "bind", "监听地址", "127.0.0.1")
            self.field(frame, 2, "port", "监听端口", str(DEFAULT_PORT))
            self.field(frame, 3, "output", "保存目录", str(directory / "received"), self.pick_directory)
            self.field(frame, 4, "window", "接收窗口上限", "64")
            self.actions(frame, "开始监听", "停止监听")
        ttk.Separator(frame).grid(row=6, column=0, columnspan=3, sticky="ew", pady=(12, 10))
        ttk.Label(frame, textvariable=self.status, style="Status.TLabel", wraplength=535).grid(
            row=7, column=0, columnspan=3, sticky="w")
        ttk.Progressbar(frame, variable=self.progress, maximum=100).grid(
            row=8, column=0, columnspan=3, sticky="ew", pady=(8, 3))
        ttk.Label(frame, textvariable=self.count).grid(row=9, column=0, columnspan=3, sticky="w")
        ttk.Label(frame, textvariable=self.details, wraplength=535, justify="left").grid(
            row=10, column=0, columnspan=3, sticky="w", pady=(7, 0))
        ttk.Label(frame, textvariable=self.log_label, wraplength=535).grid(
            row=11, column=0, columnspan=3, sticky="w", pady=(8, 0))
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(60, self.tick)

    def field(self, frame: ttk.Frame, row: int, key: str, label: str, default: str, browse=None) -> None:
        value = self.fields[key] = tk.StringVar(value=default)
        ttk.Label(frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=3)
        entry = ttk.Entry(frame, textvariable=value)
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        self.editable.append(entry)
        if browse is not None:
            button = ttk.Button(frame, text="浏览…", command=browse)
            button.grid(row=row, column=2, padx=(6, 0), pady=3)
            self.editable.append(button)

    def actions(self, frame: ttk.Frame, start: str, pause: str) -> None:
        self.buttons = ttk.Frame(frame)
        self.buttons.grid(row=5, column=0, columnspan=3, sticky="w", pady=(8, 0))
        self.start_button = ttk.Button(self.buttons, text=start, command=self.begin)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(self.buttons, text=pause, command=self.request_stop, state="disabled")
        self.stop_button.pack(side="left", padx=(8, 0))

    def pick_file(self) -> None:
        if selected := filedialog.askopenfilename(parent=self.root):
            self.fields["file"].set(selected)

    def pick_directory(self) -> None:
        if selected := filedialog.askdirectory(parent=self.root):
            self.fields["output"].set(selected)

    def begin(self, resume: bool = False) -> None:
        if self.worker is not None:
            return
        fields = {key: value.get().strip() for key, value in self.fields.items()}
        if self.role == "send":
            fields["adaptive_rto"] = self.adaptive_rto.get()
        try:
            for key in ("port", "window", "rto_ms", "delay_ms", "seed"):
                if key in fields:
                    fields[key] = int(fields[key])
            for key in ("loss", "reorder", "duplicate"):
                if key in fields:
                    fields[key] = float(fields[key])
            if not 1 <= fields["port"] <= 65535:
                raise ValueError("端口须在 1–65535 之间")
            if self.role == "send" and not fields["file"]:
                raise ValueError("请选择要发送的文件")
            if self.role == "receive" and (not fields["output"] or not fields["bind"]):
                raise ValueError("请输入监听地址和保存目录")
        except ValueError as exc:
            self.status.set(f"输入无效 · {exc}")
            return
        self.stop = threading.Event()
        self.next_progress = 0.0
        self.progress.set(0)
        self.count.set("0 B")
        self.details.set("")
        self.rto_label.set("")
        self.status.set("正在准备…")
        log = self.directory / "logs" / "live" / f"{self.role}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.jsonl"
        self.log_label.set(f"日志 · {log}")
        self.set_busy(True)
        self.worker = threading.Thread(target=self.run, args=(fields, resume, log), daemon=True)
        self.worker.start()

    def run(self, fields: dict, resume: bool, log: Path) -> None:
        try:
            with Events(self.role, log, self.observe) as events:
                try:
                    if self.role == "receive":
                        receiver = Receiver(Path(fields["output"]), fields["window"], events)
                        receiver.serve((fields["bind"], fields["port"]), self.stop)
                    else:
                        options = Options(fields["window"], fields["rto_ms"], self.directory / ".send-state", resume,
                                          adaptive_rto=fields["adaptive_rto"])
                        target = endpoint(fields["host"], fields["port"])
                        weak = WeakLink(fields["loss"], fields["delay_ms"], fields["reorder"],
                                        fields["duplicate"], fields["seed"])
                        send_file(Path(fields["file"]), target, options, weak, events, self.stop)
                except Paused as exc:
                    events.emit("pause_notice", message=str(exc))
                except (ValueError, OSError, TransferError) as exc:
                    events.emit("failed", message=str(exc))
        except OSError as exc:
            self.inbox.put(dict(event="failed", message=f"无法打开日志：{exc}"))
        finally:
            self.inbox.put(dict(event="idle"))

    def observe(self, row: dict) -> None:
        event = row["event"]
        if event in ("progress", "receive_progress"):
            now = time.monotonic()
            if now < self.next_progress and row["confirmed"] < row["total"]:
                return
            self.next_progress = now + 0.08
        elif event not in ("listening", "receiver_stopped", "hashing", "accepted", "verification_started",
                           "complete", "verified", "pause_notice", "paused", "failed", "request_error", "rto_update"):
            return
        self.inbox.put(row)

    def set_busy(self, busy: bool) -> None:
        for control in (*self.editable, self.start_button):
            control.configure(state="disabled" if busy else "normal")
        if self.role == "send":
            self.resume_button.configure(state="disabled" if busy else "normal")
        self.stop_button.configure(state="normal" if busy else "disabled")

    def request_stop(self) -> None:
        self.stop.set()
        self.stop_button.configure(state="disabled")
        self.status.set("正在停止…")

    def close(self) -> None:
        self.closing = True
        self.stop.set()

    def tick(self) -> None:
        while True:
            try:
                row = self.inbox.get_nowait()
            except queue.Empty:
                break
            self.render(row)
        if self.closing and self.worker is None:
            self.root.destroy()
        else:
            self.root.after(60, self.tick)

    def render(self, row: dict) -> None:
        event = row["event"]
        if "current_rto_ms" in row:
            mode = "自适应" if row["rto_mode"] == "adaptive" else "固定"
            self.rto_label.set(f"当前 RTO {row['current_rto_ms']:g} ms · {mode}")
        if event == "idle":
            self.worker = None
            self.set_busy(False)
        elif event == "listening":
            self.status.set(f"正在监听 {row['host']}:{row['port']}")
        elif event == "receiver_stopped":
            self.status.set("监听已停止，可以重新开始。")
        elif event == "hashing":
            self.status.set("正在计算源文件 SHA-256…")
        elif event == "accepted":
            self.status.set(f"会话 {row['session'][:8]} · 窗口 {row['window']} · 起始分片 {row['offset']}")
            if "name" in row:
                self.details.set(row["name"])
            self.progress.set(0)
            self.update_progress(row.get("confirmed", 0), row["total"])
        elif event in ("progress", "receive_progress", "paused"):
            self.update_progress(row["confirmed"], row["total"], row.get("retransmissions"))
        elif event == "verification_started":
            self.status.set("等待接收端校验 SHA-256…")
        elif event == "complete":
            self.progress.set(100)
            self.update_progress(row["total"], row["total"], row["retransmissions"])
            self.status.set(f"传输完成 · SHA-256 一致 · {row['output']}")
            self.details.set(f"耗时 {row['elapsed_s']:.3f} 秒　平均吞吐 {row['throughput_mib_s']:.3f} MiB/s"
                             f"　续传起点 {row['resume_chunk']}\nSHA-256  {row['sha256']}")
        elif event == "verified":
            if row["ok"]:
                self.progress.set(100)
            self.status.set(f"SHA-256 一致 · 已保存 {row['output']}" if row["ok"] else "校验失败 · SHA-256 不一致")
            self.details.set(f"接收 SHA-256  {row['sha256']}\n预期 SHA-256  {row['expected_sha256']}")
        elif event == "pause_notice":
            self.status.set(row["message"])
        elif event in ("failed", "request_error"):
            self.status.set(f"失败 · {row['message']}")

    def update_progress(self, confirmed: int, total: int, retries: int | None = None) -> None:
        if total:
            self.progress.set(confirmed * 100 / total)
        retries_label = f" · 重传 {retries} 次" if retries is not None else ""
        self.count.set(f"已确认 {confirmed:,} / {total:,} B{retries_label}")


def launch(role: str) -> None:
    root = tk.Tk()
    Window(root, role, Path.cwd())
    root.mainloop()
