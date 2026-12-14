from __future__ import annotations

import socket
import time

import pytest

tk = pytest.importorskip("tkinter")
from udp_transfer.gui import Window


def test_desktop_buttons_pause_and_resume(tmp_path):
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"需要可用的 Tk 图形会话：{exc}")
    root.withdraw()
    other = tk.Toplevel(root)
    other.withdraw()
    receiver = Window(root, "receive", tmp_path)
    sender = Window(other, "send", tmp_path)
    src = tmp_path / "gui.bin"
    src.write_bytes(bytes(range(256)) * 512)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as check:
        check.bind(("127.0.0.1", 0))
        port = check.getsockname()[1]
    for window in (receiver, sender):
        window.fields["port"].set(str(port))

    def wait_for(condition, timeout=12):
        deadline = time.perf_counter() + timeout
        while time.perf_counter() < deadline:
            root.update()
            if condition():
                return
            time.sleep(0.01)
        pytest.fail(f"GUI 超时：{sender.status.get()} / {receiver.status.get()}")

    try:
        sender.start_button.invoke()
        assert "请选择" in sender.status.get()
        receiver.start_button.invoke()
        wait_for(lambda: "正在监听" in receiver.status.get())
        sender.fields["file"].set(str(src))
        sender.fields["delay_ms"].set("16")
        sender.fields["window"].set("4")
        sender.adaptive_rto.set(True)
        sender.start_button.invoke()
        wait_for(lambda: 1 < sender.progress.get() < 90)
        sender.stop_button.invoke()
        wait_for(lambda: sender.worker is None)
        assert "已暂停" in sender.status.get()
        sender.fields["delay_ms"].set("0")
        sender.resume_button.invoke()
        wait_for(lambda: sender.worker is None and sender.progress.get() == 100 and receiver.progress.get() == 100)
        assert "SHA-256 一致" in sender.status.get() and "SHA-256 一致" in receiver.status.get()
        assert "续传起点 0" not in sender.details.get()
        assert "自适应" in sender.rto_label.get()
        assert (tmp_path / "received" / src.name).read_bytes() == src.read_bytes()
    finally:
        for window in (sender, receiver):
            window.stop.set()
            if window.worker is not None:
                window.worker.join(timeout=3)
        root.destroy()
