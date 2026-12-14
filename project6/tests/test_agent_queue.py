import asyncio
import json
import time
from urllib.error import HTTPError
from unittest.mock import patch

import pytest

from p6.agent import Agent
from p6.common import TARGETS, database


def cached_agent(tmp_path):
    with patch("p6.agent.ssl.create_default_context"):
        agent = Agent("B", "10.0.0.1", "test", "unused", "unused", tmp_path)
        with database(agent.path) as db:
            db.execute("INSERT INTO config VALUES(?,?)",
                       (agent.host, json.dumps(dict(interval=5, targets=[TARGETS["portal"]]))))
        return Agent("B", agent.host, "test", "unused", "unused", tmp_path)


@pytest.mark.parametrize("offline", [False, True])
def test_cached_start_waits_for_clock_or_first_failure(tmp_path, offline):
    async def run():
        agent = cached_agent(tmp_path)
        def heartbeat(endpoint, payload):
            assert endpoint == "heartbeat"
            if offline:
                raise TimeoutError()
            return dict(interval=5, targets=agent.targets, server_time=time.time()-28800)
        agent.send = heartbeat
        with patch("p6.agent.measure", return_value={"target": "portal"}) as measured, \
                patch("p6.agent.trace", return_value={}) as traced:
            workers = [asyncio.create_task(agent.probes()), asyncio.create_task(agent.routes())]
            await asyncio.sleep(0.02)
            assert not measured.called and not traced.called
            workers.append(asyncio.create_task(agent.heartbeats()))
            try:
                await asyncio.wait_for(agent.first_heartbeat.wait(), timeout=2)
                for _ in range(100):
                    with database(agent.path) as db:
                        rows = db.execute("SELECT body FROM queue").fetchall()
                    if len(rows) == 2:
                        break
                    await asyncio.sleep(.01)
                assert len(rows) == 2
                for row in rows:
                    ts = json.loads(row["body"])
                    assert ts["clock_offset"] == pytest.approx(0 if offline else -28800, abs=1)
            finally:
                for task in workers:
                    task.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
    asyncio.run(run())


@pytest.mark.parametrize("mode", [409, 422, 503, "future-path"])
def test_queue_preserves_rejections_and_retries_temporary_errors(tmp_path, mode):
    async def run():
        agent = cached_agent(tmp_path)
        agent.first_heartbeat.set()
        agent.clock_anchor = time.time(), time.monotonic()
        now = time.time()
        path = mode == "future-path"
        agent.enqueue("paths" if path else "results", {}, (now, now+28800 if path else now))
        agent.enqueue("results", {}, (now, now))
        with database(agent.path) as db:
            first, second = db.execute("SELECT * FROM queue ORDER BY seq").fetchall()
        calls = []
        def send(endpoint, payload):
            rid = json.loads(payload)["result_id"]
            calls.append(rid)
            if rid == first["id"]:
                raise HTTPError("http://test", mode, "rejected", {}, None)
            return {"result_id": rid}
        agent.send = send
        task = asyncio.create_task(agent.upload())
        try:
            for _ in range(100):
                await asyncio.sleep(.01)
                with database(agent.path) as db:
                    pending = db.execute("SELECT id FROM queue ORDER BY seq").fetchall()
                    isolated = db.execute("SELECT * FROM quarantine").fetchall()
                if not pending or (mode == 503 and calls):
                    break
            if mode == 503:
                assert [r["id"] for r in pending] == [first["id"], second["id"]]
                assert not isolated
            else:
                assert not pending and len(isolated) == 1
                assert isolated[0]["body"] == first["body"]
                assert calls == ([second["id"]] if path else [first["id"], second["id"]])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())
