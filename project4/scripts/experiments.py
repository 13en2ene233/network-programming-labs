"""Real loopback TCP experiment. Isolated database; no production accounts."""
import argparse
import asyncio
import csv
import json
import math
from pathlib import Path
import socket
import statistics
import time
from uuid import uuid4

from quiz.client import Client
from quiz.config import Config, ROOT
from quiz.errors import AppError
from quiz.protocol import encode_frame, read_frame
from quiz.server import QuizServer


def summarize(latencies, *, sent, expected, received, duplicates, errors):
    values = sorted(latencies)
    def pct(fraction):
        return values[max(0, math.ceil(len(values) * fraction) - 1)] if values else None
    return {'sent': sent, 'expected_deliveries': expected, 'received': received,
            'missing': max(0, expected - received), 'duplicates': duplicates, 'errors': errors,
            'error_rate': errors / sent if sent else 0,
            'latency_ms': {'p50': statistics.median(values) if values else None,
                           'p95': pct(.95), 'max': max(values) if values else None},
            'latency_samples': len(values)}


async def scenario(name, duration):
    run_id = time.strftime('%Y%m%d-%H%M%S') + '-' + name + '-' + uuid4().hex[:5]
    folder = ROOT / 'logs' / 'experiments' / run_id
    folder.mkdir(parents=True)
    config = Config(port=0, database=folder / 'experiment.sqlite', log_dir=folder / 'server')
    core = QuizServer(config)
    await core.start()
    raw = (folder / 'samples.jsonl').open('w', encoding='utf-8', buffering=1)
    clients, fault_writer, fault_connection = [], None, None
    sent_at, acked, seen, latencies = {}, set(), set(), []
    errors, duplicates, matches_completed, answers_verified = 0, 0, 0, 0
    started = time.monotonic()

    def record(event, **data):
        raw.write(json.dumps({'event': event, 'monotonic': time.monotonic(), **data}, ensure_ascii=False) + '\n')

    def receiver(index):
        def on_event(packet):
            nonlocal duplicates
            if packet.get('event') != 'CHAT':
                return
            text = packet['data']['text']
            if not text.startswith('load:'):
                return
            tag = text.split('|', 1)[0]
            if tag not in sent_at:
                return
            key = (index, tag)
            if key in seen:
                duplicates += 1
                record('duplicate', client=index, tag=tag)
                return
            seen.add(key)
            latency = (time.perf_counter() - sent_at[tag]) * 1000
            latencies.append(latency)
            record('receive', client=index, tag=tag, latency_ms=latency)
        return on_event

    try:
        for i in range(11 if name == 'slow' else 10):
            await asyncio.to_thread(core.store.create_user, f'bot{i:02}', f'机器人{i:02}', 'experiment-pass')
        for i in range(10):
            c = Client(port=core.port, on_event=receiver(i))
            await c.connect()
            await c.login(f'bot{i:02}', 'experiment-pass')
            clients.append(c)
        state = await clients[0].request('CREATE_ROOM', {'name': '并发故障实验', 'mode': 'manual'})
        room_id = state['room']['id']
        for c in clients[1:]:
            await c.request('JOIN_ROOM', {'room_id': room_id})
        if name == 'slow':
            # The recipient advertises a genuinely small TCP receive buffer.
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
            sock.setblocking(False)
            await asyncio.get_running_loop().sock_connect(sock, ('127.0.0.1', core.port))
            reader, fault_writer = await asyncio.open_connection(sock=sock)
            async def request(message):
                fault_writer.write(encode_frame(message))
                await fault_writer.drain()
                while True:
                    packet = await read_frame(reader)
                    if packet.get('type') == 'PING':
                        fault_writer.write(encode_frame({'version': 1, 'type': 'PONG', 'request_id': uuid4().hex,
                                                        'payload': {'nonce': packet['nonce']}}))
                    if packet.get('type') == 'RESPONSE':
                        assert packet['ok'], packet
                        return packet['data']
            auth = await request({'version': 1, 'type': 'LOGIN', 'request_id': uuid4().hex,
                                  'payload': {'username': 'bot10', 'password': 'experiment-pass'}})
            await request({'version': 1, 'type': 'JOIN_ROOM', 'request_id': uuid4().hex,
                           'session_id': auth['session_id'], 'seq': 1, 'payload': {'room_id': room_id}})
            fault_connection = core.by_user[auth['user']['id']].connection
            # StreamReader otherwise prefetches up to ~128KiB; stop transport reads too.
            reader._transport.pause_reading()
            record('fault_injected', kind='real_tcp_no_read', connection_id=fault_connection.id,
                   receive_buffer=sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))
        elif name == 'partial':
            reader, fault_writer = await asyncio.open_connection('127.0.0.1', core.port)
            await asyncio.sleep(.02)
            fault_connection = next(c for c in core.connections.values() if c.session is None)
            fault_writer.write(b'\x00\x00')
            await fault_writer.drain()
            record('fault_injected', kind='partial_header', connection_id=fault_connection.id)

        assert len(core.connections) == (10 if name == 'normal' else 11)
        record('clients_ready', logged_in=10 if name != 'slow' else 11, tcp_connections=len(core.connections))
        started = time.monotonic()
        deadline = started + duration

        async def chatter(index, client):
            nonlocal errors
            n = 0
            next_at = started + index * .015
            while time.monotonic() < deadline:
                await asyncio.sleep(max(0, next_at - time.monotonic()))
                if time.monotonic() >= deadline:
                    break
                tag = f'load:{index}:{n}'
                sent_at[tag] = time.perf_counter()
                record('send', client=index, tag=tag)
                try:
                    await client.request('CHAT', {'text': tag + '|' + '网' * 880})
                    acked.add(tag)
                except (AppError, ConnectionError, TimeoutError) as exc:
                    errors += 1
                    record('request_error', client=index, tag=tag, code=getattr(exc, 'code', type(exc).__name__))
                n += 1
                next_at += .25

        async def interact():
            nonlocal matches_completed, answers_verified
            last_round, next_action = None, started
            while time.monotonic() < deadline:
                await asyncio.sleep(.1)
                if time.monotonic() < next_action:
                    continue
                try:
                    state = await clients[0].request('GET_STATE')
                    match = state['room']['match']
                    if not match or match['status'] != 'RUNNING':
                        await clients[0].request('START')
                        last_round = None
                    elif match['phase'] == 'BUZZ_OPEN' and match['round_id'] != last_round:
                        answer = (await asyncio.to_thread(core.store.match_detail, match['match_id']))['questions'][match['round_index'] - 1]['answer_index']
                        await clients[1].request('BUZZ', {'round_id': match['round_id']})
                        result = await clients[1].request('ANSWER', {'round_id': match['round_id'], 'answer_index': answer})
                        assert result['room']['match']['last_result']['winner_id'] == clients[1].user['id']
                        answers_verified += 1
                        last_round = match['round_id']
                        record('answer_verified', round_id=last_round)
                    elif match['phase'] == 'REVEAL':
                        result = await clients[0].request('NEXT', {'round_id': match['round_id']})
                        if result['room']['match']['status'] == 'COMPLETED':
                            matches_completed += 1
                    next_action = time.monotonic() + .7
                except (AppError, ConnectionError, TimeoutError) as exc:
                    record('interaction_error', code=getattr(exc, 'code', type(exc).__name__))
                    next_action = time.monotonic() + 1

        await asyncio.gather(*(chatter(i, c) for i, c in enumerate(clients)), interact())
        measured_duration = time.monotonic() - started
        await asyncio.sleep(.4)
        expected = len(acked) * 10
        received = sum(tag in acked for _, tag in seen)
        report = summarize(latencies, sent=len(sent_at), expected=expected, received=received,
                           duplicates=duplicates, errors=errors)
        report.update(run_id=run_id, scenario=name, duration=measured_duration, requested_duration=duration,
                      clients=10, fault_clients=0 if name == 'normal' else 1,
                      load={'per_client_messages_per_second': 4, 'payload_chinese_chars': 880},
                      acknowledged=len(acked), healthy_connections_alive=sum(core.is_online(core.by_user.get(c.user['id'])) for c in clients),
                      slow_disconnect_reason=fault_connection.reason if fault_connection and fault_connection.closed else None,
                      peak_queue_bytes=max(c.peak_bytes for c in core.connections.values()) if core.connections else 0,
                      fault_peak_queue_bytes=fault_connection.peak_bytes if fault_connection else 0,
                      matches_completed=matches_completed, answers_verified=answers_verified,
                      log_records_dropped=core.log.dropped, tcp_port=core.port,
                      measurement='same-process perf_counter send-before-write to complete CHAT frame receipt; healthy recipients only',
                      clock_resolution_seconds=time.get_clock_info('perf_counter').resolution,
                      environment={'python': __import__('sys').version, 'platform': __import__('platform').platform()})
        report['passed'] = (report['missing'] == 0 and errors == 0 and duplicates == 0
                            and report['healthy_connections_alive'] == 10 and answers_verified > 0
                            and core.log.dropped == 0
                            and (name != 'slow' or report['slow_disconnect_reason'] in {'queue_overflow', 'write_timeout'})
                            and (name != 'partial' or report['slow_disconnect_reason'] == 'frame_timeout'))
        (folder / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        with (folder / 'results.csv').open('w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.DictWriter(handle, fieldnames=['scenario', 'sent', 'received', 'missing', 'errors', 'p50_ms', 'p95_ms', 'max_ms'])
            writer.writeheader()
            writer.writerow({k: report[k] for k in ['scenario', 'sent', 'received', 'missing', 'errors']} |
                            {k + '_ms': report['latency_ms'][k] for k in ['p50', 'p95', 'max']})
        print(json.dumps(report, ensure_ascii=False), flush=True)
        return report
    finally:
        if fault_writer:
            fault_writer.close()
        for client in clients:
            await client.close()
        await core.stop()
        raw.close()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--duration', type=float, default=60)
    parser.add_argument('--scenario', choices=['all', 'normal', 'slow', 'partial'], default='all')
    args = parser.parse_args()
    if not 2 <= args.duration <= 600:
        parser.error('duration must be 2..600 seconds')
    results = [await scenario(name, args.duration) for name in (['normal', 'slow', 'partial'] if args.scenario == 'all' else [args.scenario])]
    if not all(r['passed'] for r in results):
        raise SystemExit(1)


if __name__ == '__main__':
    asyncio.run(main())
