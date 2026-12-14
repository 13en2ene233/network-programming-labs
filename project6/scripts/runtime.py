import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from p6.common import CENTER_PORT
from p6.__main__ import init

OPENER = build_opener(ProxyHandler({}))
PROJECT = Path(__file__).resolve().parents[1]


class Lab:
    def __init__(self, host, data, logs):
        self.host = host
        self.data = data.resolve()
        self.logs = logs.resolve()
        self.logs.mkdir(parents=True, exist_ok=True)
        self.children = {}
        self.handles = {}
        init(self.data)

    def process(self, name, args):
        out = (self.logs / f"{name}.jsonl").open("ab")
        err = (self.logs / f"{name}.stderr.txt").open("ab")
        try:
            self.children[name] = subprocess.Popen(args, cwd=PROJECT, stdout=out, stderr=err,
                                                   env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1"})
        except OSError:
            out.close()
            err.close()
            raise
        self.handles[name] = (out, err)

    def center(self, *, no_ack=False, local_controls=False):
        if "fixtures" not in self.children:
            self.process("fixtures", [sys.executable, "-m", "p6", "fixtures", "--host", self.host,
                                      "--data", str(self.data)])
        self.process("center", [sys.executable, "-m", "p6", "center", "--host", self.host, "--data", str(self.data)]
                     + (["--withhold-one-ack"] if no_ack else []) + (["--local-controls"] if local_controls else []))
        self.wait(lambda data: len(data["fixtures"]) == 3, timeout=12)

    def agent(self, identifier):
        self.process(f"agent-{identifier}", [
            sys.executable, "-m", "p6", "agent", "--host", self.host, "--id", identifier,
            "--label", f"Windows 本机 {identifier}", "--data", str(self.data / identifier),
            "--key-file", str(self.data / "keys.json"), "--ca", str(self.data / "tls" / "ca.pem"),
        ])

    def stop(self, name):
        child = self.children.pop(name, None)
        if child:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            for handle in self.handles.pop(name):
                handle.close()

    def close(self):
        for name in reversed(tuple(self.children)):
            self.stop(name)

    def request(self, pathname, payload=None, method="POST"):
        body = json.dumps(payload).encode() if payload is not None else None
        request = Request(f"http://{self.host}:{CENTER_PORT}{pathname}", data=body, method=method if body else "GET",
                          headers={"Content-Type": "application/json"})
        with OPENER.open(request, timeout=3) as response:
            return json.load(response)

    def wait(self, condition, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if any(child.poll() is not None for child in self.children.values()):
                raise RuntimeError("A Project 6 process exited. Check the captured stderr logs.")
            try:
                snapshot = self.request("/api/dashboard")
                if condition(snapshot):
                    return snapshot
            except (OSError, URLError):
                pass
            time.sleep(0.25)
        raise TimeoutError(f"Expected dashboard state was not reached in {timeout} seconds")

    def supervise(self, local_controls):
        for name, child in list(self.children.items()):
            if child.poll() is None:
                continue
            if not name.startswith("agent-"):
                raise RuntimeError(f"{name} exited. See {self.logs}")
            self.stop(name)
            if local_controls:
                (self.data / f"{name}.stop").touch()
            print(f"{name} exited. Other services are still monitoring.", flush=True)
        if local_controls:
            for agent in ("A", "B"):
                marker = self.data / f"agent-{agent}.stop"
                name = f"agent-{agent}"
                if marker.exists():
                    self.stop(name)
                elif name not in self.children:
                    self.agent(agent)

    def fault(self, target, mode):
        return self.request("/api/lab/fault", {"target": target, "mode": mode})

    def gate(self, agent, paused):
        return self.request("/api/lab/gate", {"agent": agent, "paused": paused})
