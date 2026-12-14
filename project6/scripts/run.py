import argparse
import errno
import socket
import sys
import time
import webbrowser
from pathlib import Path

from p6.common import CENTER_PORT, lab_ip

from .runtime import Lab
from .vm import VirtualAgent


def already_running(lab):
    # Check before creating any child. Otherwise Lab.wait could see the
    # previous dashboard and mistake it for a successful second startup.
    with socket.socket() as probe:
        try:
            probe.bind((lab.host, CENTER_PORT))
            return False
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
    try:
        state = lab.request("/api/dashboard")
        if isinstance(state, dict) and state.get("bind") == lab.host and "pairs" in state:
            return True
    except (OSError, ValueError):
        pass
    raise RuntimeError(f"{lab.host}:{CENTER_PORT} is busy. Cannot confirm a Project 6 dashboard.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", type=lab_ip, default="127.0.0.1")
    parser.add_argument("--data", type=Path, default=Path("data"))
    deployment = parser.add_mutually_exclusive_group()
    deployment.add_argument("--external-b", action="store_true", help="Agent B runs separately on a VM")
    deployment.add_argument("--vm-peer", help="Start Agent B on a trusted SSH peer")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    if (args.vm_peer or args.external_b) and args.host.startswith("127."):
        parser.error("Use the host-only IPv4 address when running a VM agent")
    lab = Lab(args.host, args.data, args.data / "logs")
    url = f"http://{args.host}:{CENTER_PORT}"
    if already_running(lab):
        print(f"Project 6 already running at {url}. Keeping the existing session.", flush=True)
        if args.open:
            webbrowser.open(url)
        return
    vm = VirtualAgent(args.vm_peer, lab) if args.vm_peer else None
    try:
        local = not vm and not args.external_b
        lab.center(local_controls=local)
        if local:
            for agent in ("A", "B"):
                (lab.data / f"agent-{agent}.stop").unlink(missing_ok=True)
        lab.agent("A")
        if local:
            lab.agent("B")
        print(f"Project 6: {url}", flush=True)
        if args.open:
            webbrowser.open(url)
        while True:
            lab.supervise(local)
            if vm:
                vm.supervise()
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            if vm:
                vm.stop()
        finally:
            lab.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
