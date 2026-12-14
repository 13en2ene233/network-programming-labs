"""Launch the lab Agent B over an already configured and trusted SSH connection."""

import re
import shlex
import subprocess
import time
from uuid import uuid4

from p6.common import secrets

from .runtime import PROJECT

REMOTE = "/opt/project6-p6"


class VirtualAgent:
    def __init__(self, peer, lab):
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]*@[a-zA-Z0-9.-]+", peer):
            raise ValueError("Expected a trusted SSH peer in user@host form")
        self.peer = peer
        self.lab = lab
        self.mount = f"{REMOTE}/runs/{uuid4().hex[:12]}"
        self.args = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                     "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=3"]
        self.deployed = False
        self.next_attempt = 0

    def ssh(self, command):
        return ["ssh", *self.args, self.peer, command]

    def deploy(self):
        directory = shlex.quote(self.mount)
        subprocess.run(self.ssh(f"umask 077; mkdir -p {directory}/p6 {directory}/data"), check=True)
        key = self.lab.data / "vm-B.key"
        key.write_text(secrets(self.lab.data)["B"], encoding="ascii")
        agent_modules = ["__init__.py", "__main__.py", "agent.py", "common.py", "dns.py", "probe.py"]
        try:
            subprocess.run(["scp", "-q", *self.args, *(str(PROJECT / "p6" / name) for name in agent_modules),
                            f"{self.peer}:{self.mount}/p6/"], check=True)
            subprocess.run(["scp", "-q", *self.args, str(key), str(self.lab.data / "tls" / "ca.pem"),
                            f"{self.peer}:{self.mount}/"], check=True)
        finally:
            key.unlink(missing_ok=True)
        self.deployed = True

    def start(self):
        if not self.deployed:
            self.deploy()
        # Keep the same outbox after a reboot. A broken SSH session may leave
        # its Python process alive, so acquire the lock before replacing the PID.
        command = (f"umask 077; cd {shlex.quote(self.mount)} && "
                   f"exec 9>{REMOTE}/agent-B-{self.lab.host}.lock && flock -n 9 && "
                   "echo $$ > agent.pid && exec "
                   f"{REMOTE}/runtime/python/bin/python3.11 -u -m p6 agent --host {self.lab.host} "
                   "--id B --label node4-CentOS --data data --key-file vm-B.key --ca ca.pem")
        self.lab.process("agent-B", ["ssh", "-n", *self.args, self.peer, command])

    def supervise(self):
        # Lab.supervise reaps dead SSH clients. A paused upload gate should
        # never restart a healthy agent that is still sampling.
        if "agent-B" in self.lab.children or time.monotonic() < self.next_attempt:
            return
        try:
            print(f"Connecting Agent B on {self.peer} ...", flush=True)
            self.start()
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Agent B unavailable ({exc}). Retrying in 5 seconds.", flush=True)
        self.next_attempt = time.monotonic() + 5

    def stop(self):
        if not self.deployed:
            return
        # Only stop a live process whose cwd and arguments match this exact run.
        directory = shlex.quote(self.mount)
        command = (f"cd {directory} || exit 0; test -s agent.pid || exit 0; "
                   "pid=$(cat agent.pid); [ \"$(readlink /proc/$pid/cwd)\" = \"$PWD\" ] && "
                   "grep -aq 'p6' /proc/$pid/cmdline && kill -TERM \"$pid\"; "
                   "rm -f vm-B.key")
        subprocess.run(self.ssh(command), timeout=8, check=False)
