import argparse
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from p6.common import STAGES, encode, lab_ip

from .runtime import Lab
from .vm import VirtualAgent


def pair(snapshot, agent, target):
    return next(row for row in snapshot["pairs"] if row["agent"] == agent and row["target"] == target)


def events(snapshot, kind, **fields):
    return [event for event in snapshot["events"] if event["kind"] == kind
            and all(event.get(key) == value for key, value in fields.items())]


class Experiment:
    def __init__(self, args):
        self.root = args.output / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:5])
        self.lab = Lab(args.host, self.root / "data", self.root)
        self.vm = VirtualAgent(args.vm_peer, self.lab) if args.vm_peer else None
        self.checks = []
        self.steps = self.root / "steps.jsonl"

    def passed(self, name, snapshot, **extra):
        self.checks.append(name)
        with self.steps.open("a", encoding="utf-8") as output:
            output.write(encode({"name": name, "at": time.time(), **extra, "dashboard": snapshot}) + "\n")
        print(f"PASS {name}", flush=True)
        return snapshot

    def wait_pair(self, agent, target, condition):
        return self.lab.wait(lambda dashboard: condition(pair(dashboard, agent, target)))

    def single(self, target, mode, layer, cause, status=None, threshold=2):
        start = time.time()
        self.lab.fault(target, mode)
        snapshot = self.lab.wait(lambda dash: any(
            item["details"].get("diagnosis") == f"{cause}/{layer}" and item["at"] >= start
            for item in events(dash, "alert_opened", agent="A", target="api" if target == "dns" else target)
        ))
        measured_target = "api" if target == "dns" else target
        row = pair(snapshot, "A", measured_target)["latest"]
        assert row["failed_layer"] == layer and row["cause"] == cause
        assert row["status_code"] == status
        assert row["stages"][layer]["state"] == "failed"
        assert all(row["stages"][name]["state"] == "skipped" for name in STAGES[STAGES.index(layer) + 1:])
        alert = events(snapshot, "alert_opened", agent="A", target=measured_target)[0]
        assert alert["details"]["streak"] == threshold
        self.passed(f"{target}-{mode}", snapshot, evidence=alert["evidence"])
        self.lab.fault(target, "normal")
        self.lab.wait(lambda dash: all(
            not found["verdict"]["active"] and not found["latest"]["failed_layer"] and found["latest"]["observed_at"] >= start
            for found in dash["pairs"] if target == "dns" or found["target"] == target
        ))

    def run(self):
        print(self.root.resolve(), flush=True)
        try:
            self.scenarios()
        finally:
            if self.vm:
                try:
                    self.vm.stop()
                finally:
                    self.lab.close()
            else:
                self.lab.close()

    def scenarios(self):
        self.lab.center(no_ack=True, local_controls=not self.vm)
        self.lab.request("/api/settings", {"interval": 2, "threshold": 2, "enabled": ["portal", "api"]}, "PUT")
        self.lab.agent("A")
        if self.vm:
            self.vm.start()
        else:
            self.lab.agent("B")
        baseline = self.lab.wait(lambda dash: all(
            row["latest"] and not row["latest"]["failed_layer"] and row["path"] for row in dash["pairs"]
        ), timeout=35)
        assert all(row["online"] for row in baseline["agents"].values()) and len(baseline["agents"]) == 2
        assert all(row["latest"]["certificate"]["sha256"] for row in baseline["pairs"])
        if self.vm:
            assert all(row["path"]["hops"] for row in baseline["pairs"] if row["agent"] == "B")
        self.passed("baseline-paths", baseline)
        assert all(entry["state"] == "healthy" for entry in baseline["consensus"].values())
        center_log = (self.root / "center.jsonl").read_text(encoding="utf-8")
        assert '"event":"ack_withheld"' in center_log and '"duplicate":true' in center_log
        self.passed("idempotent-ack-retry", baseline)

        if not self.vm:
            before = self.lab.children["agent-B"].pid
            self.lab.request("/api/lab/process", {"agent": "B", "paused": True})
            self.lab.supervise(True)
            assert "agent-B" not in self.lab.children
            offline = self.lab.wait(lambda data: not data["agents"]["B"]["online"])
            assert offline["agents"]["A"]["online"]
            assert all(item["state"] == "single" for item in offline["consensus"].values())
            self.lab.request("/api/lab/process", {"agent": "B", "paused": False})
            self.lab.supervise(True)
            restored = self.lab.wait(lambda data: data["agents"]["B"]["online"] and
                                     all(item["state"] == "healthy" for item in data["consensus"].values()))
            assert self.lab.children["agent-B"].pid != before
            self.passed("agent-process-restart", restored, old_pid=before, new_pid=self.lab.children["agent-B"].pid)

        self.single("portal", "dns", "dns", "target")
        self.single("portal", "tcp", "tcp", "target")
        self.single("portal", "tls", "tls", "target")
        self.single("api", "http", "http", "target", 503)
        self.single("dns", "down", "dns", "dns_dependency")
        self.lab.fault("api", "delay")
        delay = self.wait_pair("A", "api", lambda row: row["latest"]["stages"]["http"].get("ms", 0) >= 700)
        assert not pair(delay, "A", "api")["latest"]["failed_layer"]
        self.passed("http-delay", delay)
        self.lab.fault("api", "normal")

        self.lab.request("/api/settings", {"interval": 2, "threshold": 3, "enabled": ["portal", "api"]}, "PUT")
        self.single("api", "http", "http", "target", 503, threshold=3)
        self.lab.request("/api/settings", {"interval": 2, "threshold": 2, "enabled": ["portal", "api"]}, "PUT")

        compound_at = time.time()
        self.lab.fault("portal", "tls")
        self.lab.fault("api", "http")
        compound = self.lab.wait(lambda dash: all(
            row["verdict"]["active"] and row["latest"]["failed_layer"] == ("tls" if row["target"] == "portal" else "http")
            for row in dash["pairs"]
        ))
        assert all(item["state"] == "confirmed" for item in compound["consensus"].values())
        self.passed("compound-layer-evidence", compound)
        self.lab.gate("B", True)
        self.lab.wait(lambda dash: not dash["agents"]["B"]["online"])
        time.sleep(4)
        paused = self.lab.request("/api/dashboard")
        assert paused["agents"]["A"]["online"] and not paused["agents"]["B"]["online"]
        assert any(event["at"] >= compound_at for event in events(paused, "agent_offline", agent="B"))
        self.passed("compound-b-offline", paused)
        self.lab.gate("B", False)
        returned = self.lab.wait(lambda dash: dash["agents"]["B"]["online"] and any(
            item["late"] and item["observed_at"] >= compound_at for row in dash["pairs"] if row["agent"] == "B"
            for item in row["history"]
        ))
        self.passed("compound-b-backfill", returned)
        self.lab.fault("portal", "normal")
        one = self.lab.wait(lambda dash: all(
            bool(row["verdict"]["active"]) == (row["target"] == "api") for row in dash["pairs"]
        ))
        self.passed("compound-portal-recovered", one)
        self.lab.fault("api", "normal")
        recovered = self.lab.wait(lambda dash: all(
            not row["verdict"]["active"] and not row["latest"]["failed_layer"] for row in dash["pairs"]
        ))
        self.passed("compound-api-recovered", recovered)

        restart_at = time.time()
        self.lab.stop("center")
        time.sleep(11)
        self.lab.center()
        restarted = self.lab.wait(lambda dash: len(events(dash, "center_started")) == 2
                                 and len(dash["agents"]) == 2 and all(row["online"] for row in dash["agents"].values())
                                 and all(any(r["late"] and not r["failed_layer"] and r["observed_at"] >= restart_at
                                             for r in row["history"]) for row in dash["pairs"]))
        assert all(row["metrics"]["total"] >= 10 for row in restarted["pairs"])
        assert not any(row["at"] >= restart_at for row in events(restarted, "alert_opened"))
        assert restarted["settings"]["interval"] == 2
        self.passed("center-restart-persistent-backfill", restarted)
        self.export(restarted)

    def export(self, snapshot):
        (self.root / "dashboard.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        with (self.root / "metrics.csv").open("w", encoding="utf-8-sig", newline="") as output:
            names = ["agent", "target", *snapshot["pairs"][0]["metrics"]]
            table = csv.DictWriter(output, fieldnames=names)
            table.writeheader()
            for row in snapshot["pairs"]:
                table.writerow({"agent": row["agent"], "target": row["target"], **row["metrics"]})
        (self.root / "report.md").write_text(
            "# Project 6 实验记录\n\n"
            + ("拓扑为 Windows 中心端与 Agent A，CentOS node4 上运行 Agent B。\n\n" if self.vm else
               "拓扑为 Windows 本机多进程，实验服务独立运行，A 和 B 各自独立探测。\n\n")
            + "".join(f"- 通过 {name}\n" for name in self.checks)
            + "\n每步完整快照在 steps.jsonl。原始探测、路径与上报在 agent-A.jsonl、agent-B.jsonl 和 center.jsonl。\n",
            encoding="utf-8",
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=lab_ip, default="127.0.0.1")
    parser.add_argument("--vm-peer", help="Trusted SSH peer with the Project 6 runtime installed")
    parser.add_argument("--output", type=Path, default=Path("data/experiments"))
    args = parser.parse_args()
    if args.vm_peer and args.host.startswith("127."):
        parser.error("Use the host-only IPv4 address when running a VM agent")
    Experiment(args).run()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
