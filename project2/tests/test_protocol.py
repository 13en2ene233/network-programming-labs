from __future__ import annotations

import hashlib
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from udp_transfer import protocol, receiver as receiver_module
from udp_transfer.__main__ import main
from udp_transfer.events import Events
from udp_transfer.protocol import FileInfo, Kind, Packet, ProtocolError
from udp_transfer.receiver import Receiver


def metadata(name="example.bin", content=b"abcdef", chunk=2):
    return FileInfo.parse(dict(name=name, size=len(content), chunks=(len(content) + chunk - 1) // chunk,
                               chunk_size=chunk, sha256=hashlib.sha256(content).hexdigest()))


def hello(info, sid, generation=1, attempt=None, window=4):
    return Packet.control(Kind.HELLO, sid, **info.fields(), window=window,
                          generation=generation, attempt=attempt or uuid.uuid4().hex)


@pytest.mark.parametrize("name", ["../file.txt", "NUL.txt", "C:\\foo", "bad\nname", "a.", "a/xyz", "\udfff"])
def test_rejects_invalid_target_names(name):
    with pytest.raises(ProtocolError):
        metadata(name=name)


def test_packet_round_trip_and_crc():
    original = Packet(Kind.DATA, uuid.uuid4(), 4, b"\x00\xff")
    wire = original.encode()
    assert Packet.decode(wire) == original
    with pytest.raises(ProtocolError, match="长度"):
        Packet.decode(wire[:-1])
    with pytest.raises(ProtocolError, match="CRC32"):
        Packet.decode(wire[:-1] + b"\x11")


def test_cli_reports_invalid_listen_port(capsys):
    with pytest.raises(SystemExit) as result:
        main(["receive", "--port", "65536"])
    assert result.value.code == 2
    assert "监听端口" in capsys.readouterr().err


def test_bad_length_crc_unknown_session_and_premature_finish(tmp_path):
    sid, peer = uuid.uuid4(), ("127.0.0.1", 12345)
    with Events("receive") as events:
        receiver = Receiver(tmp_path, 4, events)
        wire = Packet(Kind.DATA, sid, 0, b"ab").encode()
        assert receiver.handle(b"garbage", peer) is None
        assert receiver.handle(wire, peer).fields()["code"] == "unknown_session"
        invalid = hello(metadata(), sid)
        fields = invalid.fields()
        fields["chunks"] = 7
        assert receiver.handle(Packet.control(Kind.HELLO, sid, **fields).encode(), peer).kind == Kind.ERROR
        assert list(receiver.directory.iterdir()) == []
        assert receiver.handle(invalid.encode(), peer).kind == Kind.ACCEPT
        for broken in (wire[:-1], wire[:-1] + b"z"):
            assert receiver.handle(broken, peer).fields()["code"] == "bad_packet"
        assert receiver.handle(Packet(Kind.DATA, sid, 0, b"abc").encode(), peer).fields()["code"] == "bad_data"
        assert receiver.handle(Packet(Kind.FIN, sid, 3).encode(), peer).fields()["code"] == "incomplete"
        assert receiver.active[sid].part.read_bytes() == b""


def test_window_duplicate_and_cumulative_ack(tmp_path):
    sid, peer = uuid.uuid4(), ("127.0.0.1", 12345)
    with Events("receive") as events:
        receiver = Receiver(tmp_path, 2, events)
        accept = receiver.handle(hello(metadata(), sid).encode(), peer)
        assert accept.fields()["window"] == 2
        for seq, payload, ack in [(2, b"ef", 0), (1, b"cd", 0), (1, b"cd", 0),
                                  (0, b"ab", 2), (0, b"ab", 2), (2, b"ef", 3)]:
            reply = receiver.handle(Packet(Kind.DATA, sid, seq, payload).encode(), peer)
            assert (reply.kind, reply.seq) == (Kind.ACK, ack)
        part = receiver.active[sid].part
        assert part.read_bytes() == b"abcdef"
        final = receiver.handle(Packet(Kind.FIN, sid, 3).encode(), peer)
        assert final.fields()["ok"] is True
        assert (tmp_path / "example.bin").read_bytes() == b"abcdef"
        assert not part.exists()


def test_corrupt_file_never_publishes(tmp_path):
    sid, peer = uuid.uuid4(), ("127.0.0.1", 12345)
    with Events("receive") as events:
        receiver = Receiver(tmp_path, 4, events)
        assert receiver.handle(hello(metadata(), sid).encode(), peer).kind == Kind.ACCEPT
        for seq in range(3):
            assert receiver.handle(Packet(Kind.DATA, sid, seq, b"XX").encode(), peer).seq == seq + 1
        fin = Packet(Kind.FIN, sid, 3).encode()
        result = receiver.handle(fin, peer)
        assert result.fields()["ok"] is False
        assert not receiver.active[sid].part.exists()
        assert not (tmp_path / "example.bin").exists()
        assert receiver.handle(fin, peer) == result


def test_reload_truncates_uncommitted_tail_and_rejects_old_round(tmp_path):
    sid, peer = uuid.uuid4(), ("127.0.0.1", 12345)
    info = metadata()
    with Events("receive") as events:
        receiver = Receiver(tmp_path, 4, events)
        greeting = hello(info, sid)
        receiver.handle(greeting.encode(), peer)
        receiver.handle(Packet(Kind.DATA, sid, 0, b"ab").encode(), peer)
        part = receiver.active[sid].part
        with part.open("ab") as stream:
            stream.write(b"uncommitted")
        receiver = Receiver(tmp_path, 4, events)
        assert receiver.handle(hello(info, sid, generation=2).encode(), peer).seq == 1
        assert part.read_bytes() == b"ab"
        rejected = receiver.handle(greeting.encode(), ("127.0.0.1", 12222))
        assert rejected.fields()["code"] == "stale_attempt"


@pytest.mark.skipif(os.name != "nt", reason="验证 Windows 文件共享行为")
def test_checkpoint_retries_an_actual_windows_file_lock(tmp_path, monkeypatch):
    target = tmp_path / "checkpoint.json"
    protocol.write_json(target, {"prefix": 1})
    lock_observed = threading.Event()
    replace = os.replace

    def observe_replace(source, destination):
        try:
            replace(source, destination)
        except OSError as exc:
            if getattr(exc, "winerror", None) in (5, 32, 33):
                lock_observed.set()
            raise

    monkeypatch.setattr(protocol.os, "replace", observe_replace)
    with ThreadPoolExecutor(max_workers=1) as tasks:
        with target.open("rb") as locked:
            commit = tasks.submit(protocol.write_json, target, {"prefix": 2})
            assert lock_observed.wait(1)
            assert locked.read() == b'{"prefix":1}'
        commit.result(timeout=2)
    assert target.read_bytes() == b'{"prefix":2}'
    assert list(tmp_path.iterdir()) == [target]


def test_storage_error_preserves_reply_and_durable_resume_offset(tmp_path, monkeypatch):
    sid, peer = uuid.uuid4(), ("127.0.0.1", 12345)
    info = metadata()
    rows = []
    with Events("receive", observer=rows.append) as events:
        receiver = Receiver(tmp_path, 4, events)
        receiver.handle(hello(info, sid).encode(), peer)
        assert receiver.handle(Packet(Kind.DATA, sid, 0, b"ab").encode(), peer).seq == 1
        part = receiver.active[sid].part
        with monkeypatch.context() as patch:
            def denied(_path, _data):
                raise PermissionError("checkpoint unavailable")

            patch.setattr(receiver_module, "write_json", denied)
            failure = receiver.handle(Packet(Kind.DATA, sid, 1, b"cd").encode(), peer)
            assert failure.kind == Kind.ERROR and failure.fields()["code"] == "storage_error"
            assert receiver.handle(Packet(Kind.DATA, sid, 2, b"ef").encode(), peer) == failure
        errors = [row for row in rows if row["event"] == "request_error"]
        assert len(errors) == 1 and errors[0]["detail"] == "checkpoint unavailable"
        assert part.read_bytes() == b"abcd"
        resumed = receiver.handle(hello(info, sid, generation=2).encode(), peer)
        assert (resumed.kind, resumed.seq) == (Kind.ACCEPT, 1)
        assert part.read_bytes() == b"ab"
        assert receiver.handle(Packet(Kind.DATA, sid, 1, b"cd").encode(), peer).seq == 2
        assert receiver.handle(Packet(Kind.DATA, sid, 2, b"ef").encode(), peer).seq == 3
        assert receiver.handle(Packet(Kind.FIN, sid, 3).encode(), peer).fields()["ok"] is True
