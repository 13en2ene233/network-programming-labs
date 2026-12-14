"""One WebSocket maps to one TCP connection; no account/game state here."""
import asyncio
import contextlib
import json
import os
from urllib.parse import urlsplit

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import ROOT
from .errors import AppError
from .protocol import MAX_FRAME, decode_json, encode_frame, read_frame


def create_app(tcp_host='127.0.0.1', tcp_port=9104):
    app = FastAPI(title='像素抢答大厅', docs_url=None, redoc_url=None)

    @app.get('/health')
    async def health():
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(tcp_host, tcp_port), 1)
            writer.close()
            await writer.wait_closed()
            return {'ok': True, 'tcp': True}
        except (OSError, TimeoutError):
            return {'ok': False, 'tcp': False}

    @app.websocket('/ws')
    async def websocket(ws: WebSocket):
        origin = ws.headers.get('origin')
        if origin and (urlsplit(origin).netloc != ws.headers.get('host') or urlsplit(origin).scheme not in {'http', 'https'}):
            await ws.close(code=1008)
            return
        await ws.accept()
        writer = None
        tasks = []
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(tcp_host, tcp_port), 3)
            writer.transport.set_write_buffer_limits(high=32768, low=8192)

            async def to_tcp():
                while True:
                    text = await asyncio.wait_for(ws.receive_text(), 20)
                    raw = text.encode('utf-8')
                    if len(raw) > MAX_FRAME:
                        raise AppError('INVALID_LENGTH', '消息过长')
                    message = decode_json(raw)
                    writer.write(encode_frame(message))
                    await asyncio.wait_for(writer.drain(), 3)

            async def to_browser():
                while True:
                    message = await read_frame(reader)
                    # Do not prefetch another TCP frame until browser send completes.
                    await asyncio.wait_for(ws.send_text(json.dumps(message, ensure_ascii=False, separators=(',', ':'))), 3)

            tasks = [asyncio.create_task(to_tcp()), asyncio.create_task(to_browser())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (WebSocketDisconnect, ConnectionError, OSError, asyncio.IncompleteReadError, TimeoutError, AppError, RuntimeError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if writer:
                writer.close()
                with contextlib.suppress(OSError, ConnectionError, TimeoutError):
                    await asyncio.wait_for(writer.wait_closed(), 2)
            with contextlib.suppress(RuntimeError, OSError, WebSocketDisconnect):
                await ws.close()

    @app.get('/')
    async def index():
        return FileResponse(ROOT / 'frontend' / 'index.html')

    frontend = ROOT / 'frontend'
    if frontend.exists():
        # Explicit asset mounts retain /ws and /health and do not expose data/logs.
        for name in ('js', 'assets'):
            directory = frontend / name
            if directory.exists():
                app.mount('/' + name, StaticFiles(directory=directory), name=name)

        @app.get('/styles.css')
        async def stylesheet():
            return FileResponse(frontend / 'styles.css')

        app.mount('/static', StaticFiles(directory=frontend), name='static')
    return app


app = create_app(tcp_port=int(os.environ.get('QUIZ_TCP_PORT', '9104')))


if __name__ == '__main__':
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8104)
    parser.add_argument('--tcp-port', type=int, default=9104)
    parser.add_argument('--host', default='0.0.0.0')
    args = parser.parse_args()
    uvicorn.run(create_app(tcp_port=args.tcp_port), host=args.host, port=args.port,
                ws_max_size=MAX_FRAME, ws_max_queue=8, ws_per_message_deflate=False, timeout_graceful_shutdown=3)
