import asyncio
import json
import ssl
import time
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from .common import CENTER_PORT, HEARTBEAT_SECONDS, TARGETS, database, encode, log
from .probe import measure, trace


class Agent:
    def __init__(self, agent, host, label, key, ca, data):
        self.agent = agent
        self.host = host
        self.label = label
        self.key = key
        self.context = ssl.create_default_context(cafile=str(ca))
        self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        data.mkdir(parents=True, exist_ok=True)
        self.path = data / "outbox.sqlite3"
        self.interval = 5
        self.targets = list(TARGETS.values())
        self.opener = build_opener(ProxyHandler({}))
        self.configured = asyncio.Event()
        self.first_heartbeat = asyncio.Event()
        self.clock_anchor = None
        with database(self.path) as connection:
            connection.execute("CREATE TABLE IF NOT EXISTS queue (seq INTEGER PRIMARY KEY, id TEXT UNIQUE, "
                               "endpoint TEXT NOT NULL, body TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS config (host TEXT PRIMARY KEY, body TEXT NOT NULL)")
            connection.execute("CREATE TABLE IF NOT EXISTS quarantine (seq INTEGER, id TEXT PRIMARY KEY, "
                               "endpoint TEXT NOT NULL, body TEXT NOT NULL, reason TEXT NOT NULL, isolated_at REAL NOT NULL)")
            previous = connection.execute("SELECT body FROM config WHERE host=?", (host,)).fetchone()
            if previous:
                self.apply_config(json.loads(previous["body"]))

    def sample_time(self):
        local = time.time()
        if self.clock_anchor is None:
            return local, local
        server, reference = self.clock_anchor
        return local, server + (time.monotonic() - reference)

    def apply_config(self, reply):
        self.interval = reply["interval"]
        self.targets = [TARGETS[target["id"]] for target in reply["targets"] if target["id"] in TARGETS]
        self.configured.set()

    def send(self, endpoint, payload):
        request = Request(f"http://{self.host}:{CENTER_PORT}/api/agents/{self.agent}/{endpoint}", data=payload,
                          headers={"X-Agent-Key": self.key, "Content-Type": "application/json"}, method="POST")
        with self.opener.open(request, timeout=2) as response:
            return json.load(response)

    def enqueue(self, endpoint, body, clocks):
        local, observed = clocks
        identifier = str(uuid4())
        item = {**body, "result_id": identifier, "observed_at": observed, "agent_time": local,
                "clock_offset": round(observed - local, 4)}
        with database(self.path) as connection:
            connection.execute("INSERT INTO queue(id,endpoint,body) VALUES (?,?,?)",
                               (identifier, endpoint, encode(item)))
        log("probe" if endpoint == "results" else "route", agent=self.agent, **item)

    async def heartbeats(self):
        available = None
        while True:
            try:
                with database(self.path) as connection:
                    queued = connection.execute("SELECT count(*) FROM queue").fetchone()[0]
                sent = time.monotonic()
                reply = await asyncio.to_thread(self.send, "heartbeat", encode({"label": self.label, "queued": queued}).encode())
                server_time = reply.pop("server_time", None)
                if server_time is not None:
                    self.clock_anchor = server_time, (sent + time.monotonic()) / 2
                if not self.configured.is_set() or reply != {"interval": self.interval, "targets": self.targets}:
                    with database(self.path) as connection:
                        connection.execute("INSERT OR REPLACE INTO config VALUES (?,?)", (self.host, encode(reply)))
                    self.apply_config(reply)
                if available is not True:
                    log("heartbeat_connected", agent=self.agent, queued=queued)
                available = True
            except (OSError, URLError, HTTPException, ValueError) as error:
                if available is not False:
                    log("heartbeat_unavailable", agent=self.agent, error=str(error))
                available = False
            # Cached settings permit offline sampling, but first give the center
            # one bounded chance to supply time after a VM boot or clock jump.
            self.first_heartbeat.set()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    def isolate(self, row, reason):
        with database(self.path) as connection:
            connection.execute("INSERT INTO quarantine(seq,id,endpoint,body,reason,isolated_at) VALUES(?,?,?,?,?,?)",
                               (row["seq"], row["id"], row["endpoint"], row["body"], reason, time.time()))
            connection.execute("DELETE FROM queue WHERE seq=? AND id=?", (row["seq"], row["id"]))
        log("upload_isolated", agent=self.agent, result_id=row["id"], reason=reason)

    async def upload(self):
        await self.first_heartbeat.wait()
        while True:
            with database(self.path) as connection:
                row = connection.execute("SELECT * FROM queue ORDER BY seq LIMIT 1").fetchone()
            if row is None:
                await asyncio.sleep(0.25)
                continue
            if self.clock_anchor and json.loads(row["body"])["observed_at"] > self.sample_time()[1] + 5:
                self.isolate(row, "timestamp ahead of center by more than 5 seconds")
                continue
            try:
                ack = await asyncio.to_thread(self.send, row["endpoint"], row["body"].encode())
                if ack.get("result_id") != row["id"]:
                    raise ValueError("invalid acknowledgment")
            except (OSError, URLError, HTTPException, ValueError) as error:
                if isinstance(error, HTTPError) and error.code in (409, 422):
                    self.isolate(row, f"HTTP {error.code}: {error.reason}")
                    error.close()
                    continue
                log("upload_delayed", agent=self.agent, result_id=row["id"], error=str(error))
                await asyncio.sleep(1)
                continue
            with database(self.path) as connection:
                connection.execute("DELETE FROM queue WHERE seq=?", (row["seq"],))
            log("upload_ack", agent=self.agent, **ack)

    async def probes(self):
        await self.first_heartbeat.wait()
        await self.configured.wait()
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            clocks = self.sample_time()
            results = await asyncio.gather(*(measure(target, self.host, self.context) for target in self.targets))
            for result in results:
                self.enqueue("results", result, clocks)
            await asyncio.sleep(max(0.05, self.interval - (loop.time() - started)))

    async def routes(self):
        await self.first_heartbeat.wait()
        await self.configured.wait()
        while True:
            snapshot = self.targets
            if snapshot:
                clocks = self.sample_time()
                observed = await asyncio.to_thread(trace, self.host)
                for target in snapshot:
                    self.enqueue("paths", {**observed, "target": target["id"]}, clocks)
            await asyncio.sleep(40)

    async def run(self):
        log("agent_started", agent=self.agent, label=self.label, address=self.host)
        async with asyncio.TaskGroup() as tasks:
            for work in (self.heartbeats, self.upload, self.probes, self.routes):
                tasks.create_task(work())
