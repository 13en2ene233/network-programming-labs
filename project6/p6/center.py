import asyncio
import hmac
import json
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Literal
from urllib.request import ProxyHandler, Request as Outbound, build_opener
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import store
from .common import CENTER_PORT, FIXTURE_PORT, STAGES, TARGETS, database, log, secrets
from .fixtures import TARGET_MODES

TargetId = Literal["portal", "api"]
AgentId = Literal["A", "B"]


class Heartbeat(BaseModel):
    queued: int = Field(ge=0)
    label: str = Field(min_length=1, max_length=80)


class Observation(BaseModel):
    result_id: UUID
    observed_at: float = Field(gt=0, allow_inf_nan=False)
    target: TargetId
    agent_time: float | None = Field(default=None, allow_inf_nan=False)
    clock_offset: float | None = Field(default=None, allow_inf_nan=False)


class Sample(Observation):
    config: dict
    stages: dict
    resolved_ip: str | None
    total_ms: float = Field(ge=0, le=20000, allow_inf_nan=False)
    status_code: int | None
    certificate: dict | None
    failed_layer: Literal["dns", "tcp", "tls", "http"] | None
    cause: Literal["target", "dns_dependency"] | None
    dns_reference: str | None = None

    @field_validator("stages")
    @classmethod
    def validate_stages(cls, stages):
        if set(stages) != set(STAGES) or any(
            not isinstance(stage, dict) or stage.get("state") not in ("ok", "failed", "skipped")
            for stage in stages.values()
        ):
            raise ValueError("invalid probe stages")
        return stages


class Route(Observation):
    ip: str
    command: list[str]
    raw: str = Field(max_length=16000)
    exit_code: int | None
    hops: list[dict] = Field(max_length=80)


class Settings(BaseModel):
    threshold: int = Field(ge=1, le=10)
    interval: int = Field(ge=1, le=60)
    enabled: list[TargetId] = Field(min_length=1, max_length=2)


class Fault(BaseModel):
    target: Literal["portal", "api", "dns"]
    mode: str


class Gate(BaseModel):
    agent: AgentId
    paused: bool


def application(host, root, *, once_no_ack=False, local_controls=False):
    root = Path(root)
    path = root / "center.sqlite3"
    keys = secrets(root)
    opener = build_opener(ProxyHandler({}))
    lose_ack = once_no_ack

    def fixture_state(body=None):
        query = Outbound(f"http://{host}:{FIXTURE_PORT}/state", data=body,
                         headers={"X-Fixture-Key": keys["fixture"], "Content-Type": "application/json"})
        with opener.open(query, timeout=2) as reply:
            return json.load(reply)

    async def watch():
        while True:
            store.expire(path)
            await asyncio.sleep(0.5)

    @asynccontextmanager
    async def lifespan(_):
        store.initialize(path)
        task = asyncio.create_task(watch())
        try:
            log("center_ready", address=host, port=CENTER_PORT)
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(title="Project 6", docs_url=None, redoc_url=None, lifespan=lifespan)

    def authorize(agent, key):
        if not hmac.compare_digest(key, keys[agent]):
            raise HTTPException(401, "invalid agent key")
        with database(path) as connection:
            if agent in store.settings(connection)["paused"]:
                raise HTTPException(503, "lab reporting interruption")

    def admin(request):
        origin = request.headers.get("origin")
        if request.client.host not in {"127.0.0.1", host} or (
            origin and origin not in {f"http://{host}:{CENTER_PORT}", f"http://127.0.0.1:{CENTER_PORT}"}
        ):
            raise HTTPException(403, "operator controls are limited to the host")

    @app.post("/api/agents/{agent}/heartbeat")
    async def heartbeat(agent: AgentId, body: Heartbeat, x_agent_key: str = Header(default="")):
        authorize(agent, x_agent_key)
        config = store.heartbeat(path, agent, body.queued, body.label)
        return {"interval": config["interval"], "targets": [TARGETS[key] for key in config["enabled"]],
                "server_time": time.time()}

    @app.post("/api/agents/{agent}/results")
    async def report(agent: AgentId, body: Sample, x_agent_key: str = Header(default="")):
        nonlocal lose_ack
        authorize(agent, x_agent_key)
        if body.observed_at > time.time() + 5:
            raise HTTPException(422, "probe time is ahead of center; sync the agent clock")
        try:
            payload = body.model_dump(mode="json")
            for key in ("agent_time", "clock_offset"):
                if payload[key] is None:
                    payload.pop(key)
            observation = store.save_result(path, agent, payload)
        except ValueError as error:
            raise HTTPException(409, str(error)) from error
        log("result_received", agent=agent, target=body.target, layer=body.failed_layer, **observation)
        if lose_ack and not observation["duplicate"]:
            lose_ack = False
            log("ack_withheld", agent=agent, result_id=str(body.result_id))
            raise HTTPException(503, "lab withheld acknowledgment after commit")
        return observation

    @app.post("/api/agents/{agent}/paths")
    async def path_record(agent: AgentId, body: Route, x_agent_key: str = Header(default="")):
        authorize(agent, x_agent_key)
        if body.observed_at > time.time() + 5:
            raise HTTPException(422, "path time is ahead of center; sync the agent clock")
        answer = store.save_path(path, agent, body.model_dump(mode="json"))
        log("path_received", agent=agent, target=body.target, **answer)
        return answer

    @app.get("/api/dashboard")
    def dashboard():
        try:
            fixtures = fixture_state()
        except OSError:
            fixtures = {}
        stopped = [name for name in ("A", "B") if (root / f"agent-{name}.stop").exists()] if local_controls else []
        return {**store.dashboard(path), "fixtures": fixtures, "bind": host,
                "local_controls": local_controls, "stopped": stopped}

    @app.post("/api/lab/process")
    async def process(body: Gate, request: Request):
        admin(request)
        if not local_controls:
            raise HTTPException(409, "local supervisor required")
        marker = root / f"agent-{body.agent}.stop"
        if marker.exists() != body.paused:
            if body.paused:
                marker.touch()
            else:
                marker.unlink(missing_ok=True)
            with database(path) as connection:
                store.event(connection, "stop_requested" if body.paused else "start_requested", agent=body.agent)
        return {"stopped": body.paused}

    @app.get("/api/replay")
    def replay():
        archive = Path(__file__).resolve().parents[1] / "evidence" / "vm" / "steps.jsonl"
        if not archive.is_file():
            raise HTTPException(404, "missing VM experiment")
        frames = []
        for line in archive.read_text(encoding="utf-8").splitlines():
            step = json.loads(line)
            snapshot = step["dashboard"]
            records = {sample["result_id"]: sample for row in snapshot["pairs"] for sample in row["history"]}
            referenced = {item["evidence"] for item in snapshot["events"][:6]}
            frames.append({"name": step["name"], "at": step["at"], "pairs": [
                {key: row[key] for key in ("agent", "target", "latest", "metrics", "verdict", "path")}
                for row in snapshot["pairs"]], "agents": snapshot["agents"],
                "threshold": snapshot["settings"]["threshold"], "events": snapshot["events"][:6],
                "consensus": snapshot.get("consensus", {}),
                "evidence": {key: records[key] for key in referenced if key in records},
                "late": [item for row in snapshot["pairs"] for item in row["history"] if item["late"]][:8]})
        return frames

    @app.get("/api/evidence/{identifier}")
    def evidence(identifier: UUID):
        result = store.evidence(path, str(identifier))
        if result is None:
            raise HTTPException(404, "evidence not found")
        return result

    @app.put("/api/settings")
    async def configure(body: Settings, request: Request):
        admin(request)
        return store.configure(path, {**body.model_dump(), "enabled": list(dict.fromkeys(body.enabled))})

    @app.post("/api/lab/fault")
    async def fault(body: Fault, request: Request):
        admin(request)
        if body.mode not in ({"normal", "down"} if body.target == "dns" else TARGET_MODES):
            raise HTTPException(422, "invalid lab fault")
        try:
            fixtures = await asyncio.to_thread(fixture_state, json.dumps(body.model_dump()).encode())
        except OSError as error:
            raise HTTPException(503, "fixture controller unavailable") from error
        with database(path) as connection:
            store.event(connection, "fault_injected" if body.mode != "normal" else "fixture_reset",
                        target=body.target, mode=body.mode)
        return fixtures

    @app.post("/api/lab/gate")
    async def gate(body: Gate, request: Request):
        admin(request)
        with database(path) as connection:
            paused = set(store.settings(connection)["paused"])
        desired = paused | {body.agent} if body.paused else paused - {body.agent}
        updated = store.configure(path, {"paused": sorted(desired)})
        if desired != paused:
            with database(path) as connection:
                store.event(connection, "reporting_paused" if body.paused else "reporting_resumed", agent=body.agent)
        return updated

    app.mount("/", StaticFiles(directory=Path(__file__).parent / "web", html=True))
    return app
