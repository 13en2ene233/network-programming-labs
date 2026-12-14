import argparse
import asyncio
import secrets as tokens
import sys
from pathlib import Path

from .common import AGENTS, CENTER_PORT, FIXTURE_PORT, encode, lab_ip, secrets


def init(root):
    from .fixtures import initialize

    root.mkdir(parents=True, exist_ok=True)
    initialize(root / "tls")
    keys = root / "keys.json"
    current = secrets(root) if keys.exists() else {}
    missing = set((*AGENTS, "fixture")) - current.keys()
    if missing:
        current.update({name: tokens.token_urlsafe(32) for name in sorted(missing)})
        keys.write_text(encode(current), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Project 6")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("init")
    prepare.add_argument("--data", type=Path, default=Path("data"))
    center = commands.add_parser("center")
    center.add_argument("--host", type=lab_ip, default="127.0.0.1")
    center.add_argument("--data", type=Path, default=Path("data"))
    center.add_argument("--withhold-one-ack", action="store_true")
    center.add_argument("--local-controls", action="store_true")
    fixture = commands.add_parser("fixtures")
    fixture.add_argument("--host", type=lab_ip, default="127.0.0.1")
    fixture.add_argument("--data", type=Path, default=Path("data"))
    agent = commands.add_parser("agent")
    agent.add_argument("--id", choices=AGENTS, required=True)
    agent.add_argument("--host", type=lab_ip, default="127.0.0.1")
    agent.add_argument("--label", required=True)
    agent.add_argument("--data", type=Path, required=True)
    agent.add_argument("--key-file", type=Path, required=True)
    agent.add_argument("--ca", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "init":
        init(args.data)
    elif args.command in ("center", "fixtures"):
        import uvicorn

        init(args.data)
        if args.command == "center":
            from .center import application

            app = application(args.host, args.data, once_no_ack=args.withhold_one_ack, local_controls=args.local_controls)
            port = CENTER_PORT
        else:
            from .fixtures import control_application

            app = control_application(args.host, args.data / "tls", secrets(args.data)["fixture"])
            port = FIXTURE_PORT
        uvicorn.run(app, host=args.host, port=port, access_log=False, timeout_graceful_shutdown=3)
    else:
        from .agent import Agent

        key = secrets(args.key_file.parent)[args.id] if args.key_file.name == "keys.json" else args.key_file.read_text(
            encoding="utf-8",
        ).strip()
        asyncio.run(Agent(args.id, args.host, args.label, key, args.ca, args.data).run())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except KeyboardInterrupt:
        pass
