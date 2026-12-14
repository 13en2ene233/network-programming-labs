"""Run the independent TCP core and web gateway with one lifecycle."""
import argparse
import asyncio
from pathlib import Path

import uvicorn

from quiz.config import Config
from quiz.gateway import create_app
from quiz.server import QuizServer


async def run(args):
    core = QuizServer(Config(port=args.tcp_port, database=args.database))
    await core.start()
    web = uvicorn.Server(uvicorn.Config(create_app(tcp_port=core.port), host=args.host, port=args.port,
                                       ws_max_size=65536, ws_max_queue=8, ws_per_message_deflate=False,
                                       timeout_graceful_shutdown=3, log_level='info'))
    print(f'像素抢答大厅 http://127.0.0.1:{args.port} / TCP {core.port}', flush=True)
    try:
        await web.serve()
    finally:
        await core.stop()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8104)
    parser.add_argument('--tcp-port', type=int, default=9104)
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--database', type=Path, default=Config.database)
    options = parser.parse_args()
    try:
        asyncio.run(run(options))
    except KeyboardInterrupt:
        pass
