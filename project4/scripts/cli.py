"""Interactive direct TCP client; use /help for protocol examples."""
import argparse
import asyncio
from getpass import getpass
import json

from quiz.client import Client


async def run(args):
    client = Client(port=args.port, on_event=lambda message: print('\n' + json.dumps(message, ensure_ascii=False)))
    await client.connect()
    try:
        await client.login(args.username, await asyncio.to_thread(getpass, '密码: '))
        print('输入 JSON 如 {"type":"LIST_ROOMS"}；/quit退出。')
        while True:
            line = await asyncio.to_thread(input, '> ')
            if line == '/quit':
                await client.request('LOGOUT')
                break
            try:
                message = json.loads(line)
                result = await client.request(message['type'], message.get('payload', {}))
                print(json.dumps(result, ensure_ascii=False, indent=2))
            except Exception as exc:
                print(str(exc))
    finally:
        await client.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('username')
    parser.add_argument('--port', type=int, default=9104)
    asyncio.run(run(parser.parse_args()))
