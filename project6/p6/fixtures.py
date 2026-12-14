"""Local course services and reproducible faults."""

import asyncio
import hmac
import ssl
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from .common import DNS_PORT, TARGETS, encode, log
from .dns import Resolver

TARGET_MODES = {"normal", "dns", "tcp", "tls", "http", "delay"}


def initialize(root):
    root = Path(root)
    if all((root / name).is_file() for name in ("ca.pem", "good.pem", "good.key", "wrong.pem", "wrong.key")):
        return
    root.mkdir(parents=True, exist_ok=True)

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    # Saved lab VMs can resume with a clock behind the host. Keep full TLS validation.
    now = datetime.now(timezone.utc)
    pem = serialization.Encoding.PEM

    def issue(label, names, issuer=None, signer=None):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Project 6 Lab {label}")])
        builder = (x509.CertificateBuilder().subject_name(name).issuer_name(issuer or name)
                   .public_key(key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(days=7)).not_valid_after(now + timedelta(days=365))
                   .add_extension(x509.BasicConstraints(ca=not names, path_length=None), critical=True))
        if names:
            builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), False)
            builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            (root / f"{label}.key").write_bytes(key.private_bytes(
                pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        cert = builder.sign(signer or key, hashes.SHA256())
        (root / f"{label}.pem").write_bytes(cert.public_bytes(pem))
        return name, key

    ca, signer = issue("ca", [])
    issue("good", [target["host"] for target in TARGETS.values()], ca, signer)
    issue("wrong", ["wrong.p6.test"], ca, signer)


class Fixtures:
    def __init__(self, host, root):
        self.host = host
        self.modes = {**dict.fromkeys(TARGETS, "normal"), "dns": "normal"}
        self.hosts = {target["host"]: key for key, target in TARGETS.items()}
        self.servers = {}
        self.contexts = {}
        self.dns = None
        self.lock = asyncio.Lock()
        for label in ("good", "wrong"):
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(root / f"{label}.pem", root / f"{label}.key")
            self.contexts[label] = context

    async def start(self):
        self.dns, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: Resolver(self), local_addr=(self.host, DNS_PORT)
        )
        for key in TARGETS:
            await self.listen(key, "normal")

    async def close(self):
        for key in tuple(self.servers):
            await self.stop(key)
        if self.dns:
            self.dns.close()

    async def stop(self, key):
        server = self.servers.pop(key, None)
        if server:
            server.close()
            await server.wait_closed()

    async def listen(self, key, mode):
        async def handle(reader, writer):
            try:
                async with asyncio.timeout(4):
                    await reader.readuntil(b"\r\n\r\n")
                    active = self.modes[key]
                    if active == "delay":
                        await asyncio.sleep(0.75)
                    status = "503 Service Unavailable" if active == "http" else "200 OK"
                    payload = encode({"service": TARGETS[key]["label"], "status": status, "lab": True}).encode("utf-8")
                    writer.write(f"HTTP/1.1 {status}\r\nContent-Type: application/json; charset=utf-8\r\n"
                                 f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii") + payload)
                    await writer.drain()
            except (TimeoutError, OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                pass
            finally:
                writer.close()
                with suppress(TimeoutError, OSError):
                    await asyncio.wait_for(writer.wait_closed(), 1)

        self.servers[key] = await asyncio.start_server(
            handle, self.host, TARGETS[key]["port"], ssl=self.contexts["wrong" if mode == "tls" else "good"],
            ssl_handshake_timeout=2, limit=8192,
        )

    async def set_mode(self, key, mode):
        async with self.lock:
            previous = self.modes[key]
            if key in TARGETS and previous != mode and ({previous, mode} & {"tcp", "tls"}):
                await self.stop(key)
                try:
                    if mode != "tcp":
                        await self.listen(key, mode)
                except OSError:
                    if previous != "tcp":
                        await self.listen(key, previous)
                    raise
            self.modes[key] = mode
            log("fixture", target=key, mode=mode)


def control_application(host, root, key):
    from fastapi import FastAPI, Header, HTTPException, Request

    fixtures = Fixtures(host, root)

    @asynccontextmanager
    async def lifespan(_):
        try:
            await fixtures.start()
            log("fixtures_ready", address=host)
            yield
        finally:
            await fixtures.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def verify(request, token):
        if request.client.host != host or not hmac.compare_digest(token, key):
            raise HTTPException(403, "fixture control requires the host and internal token")

    @app.get("/state")
    async def state(request: Request, x_fixture_key: str = Header(default="")):
        verify(request, x_fixture_key)
        return fixtures.modes

    @app.post("/state")
    async def update(request: Request, x_fixture_key: str = Header(default="")):
        verify(request, x_fixture_key)
        body = await request.json()
        target, mode = body["target"], body["mode"]
        if target not in fixtures.modes or mode not in ({"normal", "down"} if target == "dns" else TARGET_MODES):
            raise HTTPException(422, "invalid fixture control")
        await fixtures.set_mode(target, mode)
        return fixtures.modes

    return app
