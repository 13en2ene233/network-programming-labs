import ipaddress
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

TARGETS = {
    "portal": {"id": "portal", "label": "课程门户", "host": "portal.p6.test", "port": 8443, "path": "/"},
    "api": {"id": "api", "label": "课程 API", "host": "api.p6.test", "port": 8444, "path": "/health"},
}
AGENTS = ("A", "B")
STAGES = ("dns", "tcp", "tls", "http")
HEALTH_NAME = "resolver.p6.test"
DNS_PORT = 15353
CENTER_PORT = 8106
FIXTURE_PORT = 8107
HEARTBEAT_SECONDS = 2
OFFLINE_SECONDS = 7


def lab_ip(value):
    address = ipaddress.IPv4Address(value)
    if not (address.is_loopback or any(address in network for network in (
        ipaddress.IPv4Network("10.0.0.0/8"),
        ipaddress.IPv4Network("172.16.0.0/12"),
        ipaddress.IPv4Network("192.168.0.0/16"),
    ))):
        raise ValueError("Project 6 expects a loopback or private lab address")
    return str(address)


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def log(event, **fields):
    print(encode(dict(event=event, at=time.time(), **fields)), flush=True)


@contextmanager
def database(path):
    connection = sqlite3.connect(path, timeout=5)
    try:
        connection.row_factory = sqlite3.Row
        with connection:
            yield connection
    finally:
        connection.close()


def secrets(root):
    return json.loads((Path(root) / "keys.json").read_text(encoding="utf-8"))
