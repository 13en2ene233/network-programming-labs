import asyncio
import socket
from uuid import uuid4

import pytest

from p6 import store
from p6.common import TARGETS, lab_ip
from p6.dns import DNSError, Resolver, read_name, resolve
from p6.probe import parse_hops


def test_trace_output_retains_rtt_timeout_and_address():
    windows = "  1    <1 ms     *     2 ms  10.0.0.1\n 2    *      *      *     Request timed out.\n"
    linux = " 1?: [LOCALHOST] pmtu 1500\n 1:  10.0.0.1   1.023ms reached\n 2:  no reply\n"
    first, second = parse_hops(windows)
    assert first["addresses"] == ["10.0.0.1"] and first["rtt"][0] == {"ms": 1.0, "upper_bound": True}
    assert first["timeouts"] == 1 and second["timeouts"] == 3
    assert parse_hops(linux)[0]["rtt"][0]["ms"] == 1.023
    assert parse_hops(linux)[1]["timeouts"] == 1


def test_route_change_requires_comparable_routes(tmp_path):
    path = tmp_path / "center.sqlite3"
    store.initialize(path)

    def route(at, raw, ip="10.0.0.1"):
        return {"result_id": str(uuid4()), "target": "portal", "observed_at": at,
                "ip": ip, "raw": raw, "hops": parse_hops(raw), "exit_code": 0, "command": []}

    direct = route(100, "1: 10.0.0.1 2ms reached")
    changed = route(102, "1: 10.0.0.2 2ms\n2: 10.0.0.1 3ms reached")
    failure = route(104, "1: no reply")
    for item in [direct, changed, failure, changed]:
        store.save_path(path, "A", item)
    changes = [row for row in store.dashboard(path, now=105)["events"] if row["kind"] == "path_changed"]
    assert len(changes) == 1 and changes[0]["evidence"] == changed["result_id"]


def test_dns_real_udp_distinguishes_invalid_name_and_resolver_down():
    class Fixture:
        host = "127.0.0.1"
        hosts = {target["host"]: key for key, target in TARGETS.items()}
        modes = {"portal": "normal", "api": "normal", "dns": "normal"}

    async def check():
        transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: Resolver(Fixture()), family=socket.AF_INET, local_addr=("127.0.0.1", 0)
        )
        try:
            port = transport.get_extra_info("sockname")[1]
            assert await resolve("portal.p6.test", "127.0.0.1", port, 1) == "127.0.0.1"
            Fixture.modes["portal"] = "dns"
            with pytest.raises(DNSError, match="NXDOMAIN"):
                await resolve("portal.p6.test", "127.0.0.1", port, 1)
            assert await resolve("resolver.p6.test", "127.0.0.1", port, 1) == "127.0.0.1"
            Fixture.modes["dns"] = "down"
            with pytest.raises(TimeoutError):
                await resolve("resolver.p6.test", "127.0.0.1", port, 0.08)
        finally:
            transport.close()

    asyncio.run(check())


def test_scope_and_invalid_dns_pointer():
    assert lab_ip("10.0.0.1") == "10.0.0.1"
    with pytest.raises(ValueError):
        lab_ip("1.1.1.1")
    with pytest.raises(DNSError):
        read_name(b"\xc0\x00", 0)
