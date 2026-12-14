"""A small IPv4-only lab resolver and client using real UDP DNS packets."""

import asyncio
import secrets
import socket
import struct

from .common import HEALTH_NAME

HEADER = struct.Struct("!6H")
RECORD = struct.Struct("!HHIH")


class DNSError(Exception):
    pass


def read_name(data, offset):
    labels = []
    next_offset = None
    seen = set()
    while offset < len(data):
        size = data[offset]
        if size == 0:
            return ".".join(labels), next_offset or offset + 1
        if size & 0xC0 == 0xC0 and offset + 1 < len(data):
            pointer = ((size & 0x3F) << 8) | data[offset + 1]
            if pointer in seen or pointer >= offset:
                break
            seen.add(pointer)
            next_offset = next_offset or offset + 2
            offset = pointer
            continue
        if size > 63 or offset + size >= len(data):
            break
        labels.append(data[offset + 1:offset + 1 + size].decode("ascii").lower())
        offset += size + 1
    raise DNSError("malformed_name")


def question(name):
    return b"".join(bytes([len(label)]) + label for label in name.encode("ascii").split(b".")) + b"\0\0\1\0\1"


class Resolver(asyncio.DatagramProtocol):
    def __init__(self, fixtures):
        self.fixtures = fixtures

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            tx, flags, count, *_ = HEADER.unpack_from(data)
            name, offset = read_name(data, HEADER.size)
            qtype, qclass = struct.unpack_from("!HH", data, offset)
            if flags & 0xF800 or count != 1 or (qtype, qclass) != (1, 1):
                return
        except (DNSError, struct.error, UnicodeError):
            return
        if self.fixtures.modes["dns"] == "down":
            return
        target = self.fixtures.hosts.get(name)
        found = name == HEALTH_NAME or bool(target and self.fixtures.modes[target] != "dns")
        response = HEADER.pack(tx, 0x8400 | (flags & 0x0100) | (0 if found else 3), 1, int(found), 0, 0)
        response += data[HEADER.size:offset + 4]
        if found:
            response += b"\xc0\x0c" + RECORD.pack(1, 1, 0, 4) + socket.inet_aton(self.fixtures.host)
        self.transport.sendto(response, addr)


async def resolve(name, host, port, timeout):
    loop = asyncio.get_running_loop()
    tx = secrets.randbits(16)
    try:
        async with asyncio.timeout(timeout):
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel:
                channel.setblocking(False)
                await loop.sock_connect(channel, (host, port))
                await loop.sock_sendall(channel, HEADER.pack(tx, 0x0100, 1, 0, 0, 0) + question(name))
                data = await loop.sock_recv(channel, 4096)
        reply_id, flags, count, answers, *_ = HEADER.unpack_from(data)
        response_name, offset = read_name(data, HEADER.size)
        if reply_id != tx or not flags & 0x8000 or count != 1 or response_name != name:
            raise DNSError("unexpected_reply")
        code = flags & 15
        if code:
            raise DNSError({2: "SERVFAIL", 3: "NXDOMAIN"}.get(code, f"rcode_{code}"))
        offset += 4
        for _ in range(answers):
            answer_name, offset = read_name(data, offset)
            kind, cls, _, size = RECORD.unpack_from(data, offset)
            offset += RECORD.size
            if answer_name == name and (kind, cls, size) == (1, 1, 4):
                return socket.inet_ntoa(data[offset:offset + size])
            offset += size
        raise DNSError("no_a_record")
    except (struct.error, UnicodeError) as error:
        raise DNSError("malformed_reply") from error
