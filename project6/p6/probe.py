import asyncio
import locale
import os
import re
import shutil
import ssl
import subprocess
import time
from contextlib import suppress
from hashlib import sha256

from .common import DNS_PORT, HEALTH_NAME, STAGES
from .dns import DNSError, resolve


def milliseconds(start):
    return round((time.perf_counter() - start) * 1000, 3)


async def measure(target, host, context, timeout=1.5):
    result = {"observed_at": time.time(), "target": target["id"], "config": target,
              "stages": {name: {"state": "skipped"} for name in STAGES}, "resolved_ip": None,
              "status_code": None, "certificate": None, "failed_layer": None, "cause": None}
    started = time.perf_counter()
    writer = None
    try:
        for layer, operation in (
            ("dns", lambda: resolve(target["host"], host, DNS_PORT, timeout)),
            ("tcp", lambda: asyncio.open_connection(result["resolved_ip"], target["port"], limit=16384)),
            ("tls", lambda: writer.start_tls(context, server_hostname=target["host"], ssl_handshake_timeout=timeout)),
            ("http", lambda: request(reader, writer, target)),
        ):
            phase = time.perf_counter()
            try:
                async with asyncio.timeout(timeout):
                    value = await operation()
                if layer == "dns":
                    if value != host:
                        raise DNSError("address_outside_lab")
                    result["resolved_ip"] = value
                elif layer == "tcp":
                    reader, writer = value
                elif layer == "tls":
                    session = writer.get_extra_info("ssl_object")
                    cert = session.getpeercert()
                    result["certificate"] = {
                        "sha256": sha256(session.getpeercert(binary_form=True)).hexdigest(),
                        "not_after": cert.get("notAfter"), "version": session.version(),
                        "names": [name for kind, name in cert.get("subjectAltName", ()) if kind == "DNS"],
                    }
                else:
                    result["status_code"] = value
                    if not 200 <= value < 300:
                        raise ValueError(f"HTTP {value}")
                result["stages"][layer] = {"state": "ok", "ms": milliseconds(phase)}
            except (TimeoutError, OSError, ValueError, DNSError, asyncio.IncompleteReadError,
                    asyncio.LimitOverrunError) as error:
                reason = getattr(error, "verify_message", None) or str(error) or type(error).__name__
                result["stages"][layer] = {"state": "failed", "ms": milliseconds(phase),
                                          "error": type(error).__name__, "reason": reason}
                result["failed_layer"] = layer
                result["cause"] = "target"
                break
        result["total_ms"] = milliseconds(started)
        if result["failed_layer"] == "dns":
            try:
                result["dns_reference"] = "ok" if await resolve(HEALTH_NAME, host, DNS_PORT, timeout) == host else "unexpected_ip"
            except (DNSError, OSError, TimeoutError):
                result["dns_reference"] = "failed"
            if result["dns_reference"] != "ok":
                result["cause"] = "dns_dependency"
        return result
    finally:
        if writer:
            writer.close()
            with suppress(TimeoutError, OSError):
                await asyncio.wait_for(writer.wait_closed(), 0.5)


async def request(reader, writer, target):
    writer.write(f'GET {target["path"]} HTTP/1.1\r\nHost: {target["host"]}\r\n'
                 'Connection: close\r\nAccept: */*\r\n\r\n'.encode("ascii"))
    await writer.drain()
    header = await reader.readuntil(b"\r\n\r\n")
    match = re.match(rb"HTTP/1\.[01] ([1-5]\d\d)(?: |\r)", header)
    if not match:
        raise ValueError("invalid HTTP status line")
    return int(match[1])


def parse_hops(output):
    hops = []
    for line in output.splitlines():
        match = re.match(r"^\s*(\d+)[: ]\s+(.+)", line)
        if not match:
            continue
        body = match[2]
        addresses = list(dict.fromkeys(re.findall(r"\b(?:\d{1,3}\.){3}\d{1,3}\b", body)))
        rtts = [{"ms": float(value.replace(",", ".")), "upper_bound": bool(bound)}
                for bound, value in re.findall(r"(<)?\s*(\d+(?:[.,]\d+)?)\s*ms\b", body)]
        hops.append({"hop": int(match[1]), "addresses": addresses, "rtt": rtts,
                     "timeouts": body.count("*") or int("no reply" in body.lower())})
    return hops


def trace(ip):
    env = {**os.environ, "LC_ALL": "C"}
    if os.name == "nt":
        command = ["tracert", "-d", "-h", "8", "-w", "350", ip]
    elif shutil.which("traceroute"):
        command = ["traceroute", "-n", "-m", "8", "-w", "1", "-q", "1", ip]
    else:
        command = ["tracepath", "-n", "-m", "4", ip]
        if shutil.which("stdbuf"):
            command[:0] = ["stdbuf", "-oL"]
    raw, code = path_command(command, env, 6)
    hops = parse_hops(raw)
    if os.name != "nt" and not any(ip in hop["addresses"] for hop in hops) and shutil.which("ping"):
        raw, code, hops = icmp_path(ip, env, raw, hops)
    return {"ip": ip, "command": command, "raw": raw, "exit_code": code, "hops": hops,
            "observed_at": time.time()}


def path_command(command, env, timeout):
    raw = ""
    code = None
    try:
        process = subprocess.run(command, timeout=timeout, capture_output=True, env=env)
        raw = (process.stdout + process.stderr).decode("oem" if os.name == "nt" else locale.getpreferredencoding(),
                                                       errors="replace")
        code = process.returncode
    except subprocess.TimeoutExpired as error:
        raw = ((error.stdout or b"") + (error.stderr or b"")).decode(errors="replace") + "\nPath command timed out"
    except OSError as error:
        raw = str(error)
    return raw, code


def icmp_path(ip, env, raw, previous):
    hops = []
    for ttl in range(1, 5):
        command = ["ping", "-n", "-c", "1", "-W", "1", "-t", str(ttl), ip]
        output, code = path_command(command, env, 2)
        raw += "\n$ " + " ".join(command) + "\n" + output
        reply = re.search(r"(?:bytes from|^From) ((?:\d{1,3}\.){3}\d{1,3})[: ]([^\n]*)", output, re.MULTILINE)
        duration = re.search(r"time[=<]([\d.]+) ms", reply[2]) if reply else None
        hops.append({"hop": ttl, "addresses": [reply[1]] if reply else [], "timeouts": int(reply is None),
                     "rtt": [{"ms": float(duration[1]), "upper_bound": "time<" in reply[2]}] if duration else []})
        if code == 0 and reply and reply[1] == ip:
            return raw, code, hops
    return raw, 1, hops or previous
