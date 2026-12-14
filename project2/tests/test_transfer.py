from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from udp_transfer.events import Events
from udp_transfer.faults import DropRule, Proxy, WeakLink
from udp_transfer.protocol import CHUNK_SIZE, TransferError
from udp_transfer.receiver import Receiver
from udp_transfer.rto import AdaptiveRto
from udp_transfer.sender import Options, Sender

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def listening(path, rows, port=0, window=64):
    addresses = queue.Queue()
    stop = threading.Event()

    def observe(row):
        rows.append(row)
        if row["event"] == "listening":
            addresses.put((row["host"], row["port"]))

    with Events("receive", observer=observe) as events:
        thread = threading.Thread(target=Receiver(path, window, events).serve,
                                  args=(("127.0.0.1", port), stop), daemon=True)
        thread.start()
        try:
            yield addresses.get(timeout=3)
        finally:
            stop.set()
            thread.join(timeout=4)
            assert not thread.is_alive()


@pytest.mark.parametrize("name,data,window", [
    ("empty.bin", b"", 1), ("观测记录.txt", "校园温度 22℃\n".encode(), 1),
    ("2m.bin", bytes(range(256)) * 8192, 16),
])
def test_real_udp_content(tmp_path, name, data, window):
    src = tmp_path / name
    src.write_bytes(data)
    output = tmp_path / "received"
    rows = []
    with listening(output, rows, window=8) as address, Events("send", observer=rows.append) as events:
        result = Sender(Options(window=window, state_dir=tmp_path / "send"), events, threading.Event()).run(src, address)
    assert (output / name).read_bytes() == data
    assert result["sha256"] == result["receiver_sha256"]
    assert result["window"] == min(8, window)
    assert result["resume_chunk"] == 0


def test_loss_reorder_duplicate_and_control_retries(tmp_path):
    output = tmp_path / "received"
    src = tmp_path / "fault.bin"
    src.write_bytes(bytes(range(255)) * 54)
    total_chunks = (src.stat().st_size + CHUNK_SIZE - 1) // CHUNK_SIZE
    rules = tuple(DropRule.parse(spec) for spec in (
        "down:ACCEPT:0:2", "up:DATA:0:3", f"down:RESULT:{total_chunks}:8",
    ))
    rows = []
    with listening(output, rows) as address, Events("test", observer=rows.append) as events:
        with Proxy(("127.0.0.1", 0), address, WeakLink(delay_ms=3, duplicate=100), events, rules) as proxy:
            proxy.start()
            options = Options(window=8, rto_ms=100, state_dir=tmp_path / "send")
            result = Sender(options, events, threading.Event()).run(src, address, via=proxy.address)
    assert (output / src.name).read_bytes() == src.read_bytes()
    assert result["retransmissions"] >= 3
    assert len([row for row in rows if row["event"] == "retransmit" and row["seq"] == 0]) == 3
    assert {"buffered", "duplicate", "duplicate_fault", "drop"} <= {row["event"] for row in rows}
    assert len([p for p in output.iterdir() if p.is_file()]) == 1
    controls = [(r["kind"], r["attempt"]) for r in rows if r["event"] == "control_tx"]
    assert ("HELLO", 2) in controls and ("FIN", 2) in controls


def test_adaptive_rto_estimates_jitter_then_backs_off_within_limits():
    timer = AdaptiveRto(0.3)
    timer.observe(0.1)
    assert timer.seconds == pytest.approx(0.3)
    timer.observe(0.14)
    assert timer.srtt == pytest.approx(0.105)
    assert timer.seconds == pytest.approx(0.295)
    timer.back_off()
    assert timer.seconds == pytest.approx(0.59)
    for _ in range(12):
        timer.back_off()
    assert timer.seconds == 10.0
    timer = AdaptiveRto(0.3)
    timer.observe(0.001)
    assert timer.seconds == 0.03


def test_adaptive_rto_uses_clean_acks_and_skips_retransmitted_data(tmp_path):
    src, output = tmp_path / "adaptive.bin", tmp_path / "received"
    src.write_bytes(bytes(range(256)) * 24)
    rows = []
    with listening(output, rows) as address, Events("send", observer=rows.append) as events:
        rules = (DropRule.parse("up:DATA:1:1"),)
        with Proxy(("127.0.0.1", 0), address, WeakLink(delay_ms=12), events, rules) as proxy:
            proxy.start()
            options = Options(window=1, state_dir=tmp_path / "state", adaptive_rto=True)
            result = Sender(options, events, threading.Event()).run(src, address, via=proxy.address)
    assert (output / src.name).read_bytes() == src.read_bytes()
    assert result["ok"] and result["rto_mode"] == "adaptive"
    updates = [row for row in rows if row["event"] == "rto_update"]
    samples = [row for row in updates if row["trigger"] == "rtt_sample"]
    backoffs = [row for row in updates if row["trigger"] == "timeout_backoff"]
    assert samples[0]["ack"] == 1
    assert backoffs[0]["seq"] == 1
    assert backoffs[0]["current_rto_ms"] == pytest.approx(backoffs[0]["previous_rto_ms"] * 2, abs=0.2)
    assert all(row["ack"] != 2 for row in samples)
    assert any(row["ack"] > 2 for row in samples)


def test_process_restart_retains_prefix_and_source_identity(tmp_path):
    output, state = tmp_path / "received", tmp_path / "send"
    src = tmp_path / "resume.bin"
    src.write_bytes(bytes(range(256)) * 2048)
    rows = []
    with listening(output, rows) as address, Events("proxy") as proxy_events:
        with Proxy(("127.0.0.1", 0), address, WeakLink(delay_ms=10), proxy_events) as proxy:
            proxy.start()
            env = {**os.environ, "PYTHONUTF8": "1"}
            command = [sys.executable, "-B", "-m", "udp_transfer", "send", "--file", str(src),
                       "--port", str(address[1]), "--via-port", str(proxy.address[1]), "--window", "4",
                       "--state-dir", str(state)]
            with subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL) as process:
                try:
                    deadline = time.monotonic() + 8
                    while not any(row["event"] == "receive_progress" and row["confirmed"] >= 4096 for row in rows):
                        assert time.monotonic() < deadline and process.poll() is None
                        time.sleep(0.01)
                finally:
                    process.kill()
                    process.wait(timeout=5)
    first = next(row for row in rows if row["event"] == "accepted")
    same_bytes = src.read_bytes()
    src.write_bytes(b"X" + same_bytes[1:])
    with listening(output, rows, port=address[1]) as address, Events("send", observer=rows.append) as events:
        options = Options(window=16, state_dir=state, resume=True)
        with pytest.raises(TransferError, match="已变化"):
            Sender(options, events, threading.Event()).run(src, address)
        src.write_bytes(same_bytes)
        result = Sender(options, events, threading.Event()).run(src, address)
    assert result["session"] == first["session"]
    assert 4096 <= result["resume_bytes"] < len(same_bytes)
    assert (output / src.name).read_bytes() == same_bytes


def test_preserves_existing_file(tmp_path):
    output = tmp_path / "received"
    output.mkdir()
    src = tmp_path / "report.bin"
    src.write_bytes(b"new")
    (output / src.name).write_bytes(b"existing")
    with listening(output, []) as address, Events("send") as events:
        result = Sender(Options(state_dir=tmp_path / "state"), events, threading.Event()).run(src, address)
    assert (output / src.name).read_bytes() == b"existing"
    assert (output / result["output"]).read_bytes() == b"new"
