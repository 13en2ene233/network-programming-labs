from __future__ import annotations

import hashlib
import json
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest

from udp_transfer import web
from udp_transfer.events import Events
from udp_transfer.web import LocalServer, WebTransfer
from udp_transfer.web_trace import WebTrace


@contextmanager
def browser_api(root):
    app = WebTransfer(root)
    with LocalServer(0, app) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"

        def fetch(path, body=None, **headers):
            if isinstance(body, dict):
                body = json.dumps(body).encode()
            if body is not None:
                headers.setdefault("X-Project2", "1")
            with urlopen(Request(base + path, body, headers), timeout=4) as response:
                return response.read()

        try:
            yield fetch
        finally:
            server.shutdown()
            app.close()
            thread.join(timeout=4)


def until(fetch, condition):
    deadline = time.perf_counter() + 12
    while time.perf_counter() < deadline:
        state = json.loads(fetch("/api/state"))
        if condition(state):
            return state
        time.sleep(0.02)
    pytest.fail(f"网页状态超时：{state}")


def test_web_rejects_second_listener_on_same_port(tmp_path):
    app = WebTransfer(tmp_path)
    with LocalServer(0, app) as server:
        with pytest.raises(OSError):
            with LocalServer(server.server_address[1], app):
                pytest.fail("第二个网页进程不应共享同一 HTTP 端口")


def test_web_trace_bounds_packet_history_and_separates_resume_rounds():
    trace = WebTrace()
    sid = uuid.uuid4().hex
    trace.observe(dict(event="accepted", session=sid, generation=1))
    for seq in range(80):
        trace.observe(dict(event="data_tx", session=sid, seq=seq))
    trace.observe(dict(event="drop", session=sid, seq=33, kind="ACK", unix_s=1))
    trace.observe(dict(event="buffered", session=sid, seq=79, unix_s=2))
    trace.observe(dict(event="rto_update", session=sid, seq=78, current_rto_ms=120, srtt_ms=40,
                       trigger="timeout_backoff"))
    state = trace.snapshot()
    assert len(state["packets"]) == 64 and state["next_sequence"] == 80
    assert state["counts"] == {"buffered": 1, "drop": 1}
    assert not next(row for row in state["packets"] if row["seq"] == 33).get("dropped")
    assert state["packets"][-1]["buffered"] and state["timing"][-1]["backoff"]
    trace.observe(dict(event="accepted", session=sid, generation=1))
    assert trace.snapshot()["counts"] == state["counts"]
    trace.observe(dict(event="accepted", session=sid, generation=2))
    assert trace.snapshot()["packets"] == [] and trace.snapshot()["counts"] == {}


def test_web_keeps_frontend_version_until_restart(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    for name, _ in web.ASSET_FILES.values():
        (assets / name).write_bytes(b"first")
    monkeypatch.setattr(web, "ASSETS", assets)
    with browser_api(tmp_path) as fetch:
        assert fetch("/") == b"first"
        (assets / "index.html").write_bytes(b"updated")
        assert fetch("/") == b"first"
        assert fetch("/history.js") == b"first"
    with browser_api(tmp_path) as fetch:
        assert fetch("/") == b"updated"


def test_web_upload_pause_restart_resume_and_download(tmp_path):
    sample = bytes(range(256)) * 512
    name = "观测样例.bin"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    with browser_api(tmp_path) as fetch:
        assert b'id="send-form"' in fetch("/")
        assert b"XMLHttpRequest" in fetch("/app.js")
        assert b"rto-graph" in fetch("/")
        with pytest.raises(HTTPError) as rejected:
            fetch("/api/listen", {"port": port}, Origin="https://invalid.example")
        assert rejected.value.code == 403
        file = json.loads(fetch("/api/upload?name=" + quote(name), sample))
        assert file["name"] == name and file["size"] == len(sample)
        fetch("/api/listen", {"port": port})
        until(fetch, lambda state: state["receive"]["phase"] == "listening")
        options = dict(file_id=file["id"], port=port, window=4, delay_ms=25, rto_mode="adaptive")
        fetch("/api/send", options)
        before = until(fetch, lambda state: 0 < state["send"].get("confirmed", 0) < len(sample))
        fetch("/api/pause", {})
        until(fetch, lambda state: state["send"]["phase"] == "paused" and not state["send"]["busy"])

    with browser_api(tmp_path) as fetch:
        assert json.loads(fetch("/api/state"))["file"] == file
        prior = json.loads(fetch("/api/history"))["items"][0]
        assert prior["session"] == before["send"]["session"] and prior["phase"] == "paused"
        assert prior["name"] == name
        fetch("/api/listen", {"port": port})
        until(fetch, lambda state: state["receive"]["phase"] == "listening")
        fetch("/api/resume", {**options, "delay_ms": 0})
        after = until(fetch, lambda state: state["send"]["phase"] == "complete" and state["receive"].get("ok"))
        assert after["send"]["session"] == before["send"]["session"]
        assert after["send"]["resume_chunk"] > 0
        assert after["send"]["rto_mode"] == "adaptive" and 30 <= after["send"]["current_rto_ms"] <= 10000
        sent_trace = after["send"]["trace"]
        assert sent_trace["session"] == after["send"]["session"] and sent_trace["next_sequence"] > 0
        assert len(sent_trace["packets"]) <= 64 and len(sent_trace["timing"]) >= 2
        assert sent_trace["timing"][-1]["rto"] == after["send"]["current_rto_ms"]
        assert after["receive"]["trace"]["session"] == sent_trace["session"]
        assert after["send"]["sha256"] == after["receive"]["sha256"] == hashlib.sha256(sample).hexdigest()
        assert fetch("/api/download?name=" + quote(after["receive"]["output"])) == sample
        history = json.loads(fetch("/api/history"))
        item, = history["items"]
        assert item["phase"] == "complete" and item["resume_chunk"] > 0 and item["ok"]
        assert item["rto_mode"] == "adaptive" and item["current_rto_ms"] == after["send"]["current_rto_ms"]
        assert item["session"] == prior["session"] and len(item["logs"]) == 4
        assert any(source["file"].startswith("receive-") for source in history["sources"])


def test_web_history_reads_existing_logs_and_pages_by_session(tmp_path):
    first, second = uuid.uuid4().hex, uuid.uuid4().hex
    logfile = tmp_path / "logs" / "receive-0123456789ab.jsonl"
    with Events("receive", logfile) as events:
        events.emit("listening", port=49720)
        events.emit("accepted", session=first, name="first.bin", total=80, offset=0)
        events.emit("accepted", session=second, name="second.bin", total=0, offset=0)
        for seq in range(66):
            events.emit("receive_progress", session=first, seq=seq, confirmed=seq + 1, total=80)
        events.emit("verified", session=second, ok=True, output="second.bin")
    with logfile.open("ab") as stream:
        stream.write(b'{"event":')
    with browser_api(tmp_path) as fetch:
        data = json.loads(fetch("/api/history"))
        assert data["total"] == 2
        assert {item["session"]: item["phase"] for item in data["items"]} == {
            first: "incomplete", second: "complete",
        }
        scoped = "/api/log?file=" + logfile.name + "&session=" + first
        page = json.loads(fetch(scoped))
        assert len(page["rows"]) == 60 and page["next_offset"] > 0
        rest = json.loads(fetch(scoped + "&offset=" + str(page["next_offset"])))
        assert rest["next_offset"] is None
        assert [row["seq"] for row in page["rows"][1:] + rest["rows"]] == list(range(66))
        unfiltered = json.loads(fetch("/api/log?file=" + logfile.name))
        assert {r.get("session") for r in unfiltered["rows"]} == {None, first, second}
        with pytest.raises(HTTPError) as rejected:
            fetch("/api/log?file=../selection.json")
        assert rejected.value.code == 400
        with logfile.open("ab") as stream:
            stream.write((f'"verified","session":"{first}","unix_s":{time.time()},"ok":true}}\n').encode())
        assert json.loads(fetch("/api/history"))["items"][0]["phase"] == "complete"
