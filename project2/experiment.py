"""Run reproducible weak-link trials with real, independent UDP processes."""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import random
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import datetime
from pathlib import Path

from udp_transfer.protocol import file_sha256

ROOT = Path(__file__).resolve().parent
LINK = dict(loss=3, delay_ms=12, reorder=12, duplicate=8, seed=292)
PROFILE = [str(arg) for key, value in LINK.items() for arg in ("--" + key.replace("_", "-"), value)]
SIZE = 512 * 1024


@contextmanager
def child(directory: Path, label: str, *args: object):
    log = directory / f"{label}.jsonl"
    console = directory / f"{label}.txt"
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    with console.open("wb") as stream:
        command = [sys.executable, "-B", "-m", "udp_transfer", *map(str, args), "--log", str(log)]
        process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
        try:
            yield process, log, console
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def records(log: Path):
    if log.exists():
        for line in log.read_bytes().splitlines():
            try:
                yield json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                # Another process may still be appending the last line.
                continue


def observe(process, log, console, predicate, timeout=12):
    deadline = time.perf_counter() + timeout
    while time.perf_counter() < deadline:
        if record := next((row for row in records(log) if predicate(row)), None):
            return record
        if process.poll() is not None:
            break
        time.sleep(0.02)
    raise RuntimeError(f"{log.name} 未产生预期事件，详见 {console}")


def run_trial(directory: Path, transient: Path, source: Path, window: int, weak: bool, interrupt: bool) -> dict:
    directory.mkdir()
    transient.mkdir()
    output, state = transient / "received", transient / "state"
    extra = []
    with ExitStack() as stack:
        receiver = stack.enter_context(child(directory, "receiver", "receive", "--port", 0, "--output", output))
        ready = observe(*receiver, lambda row: row["event"] == "listening")
        port = ready["port"]
        proxy = None
        if weak:
            proxy = stack.enter_context(child(directory, "proxy", "proxy", "--target-port", port, *PROFILE))
            proxy_ready = observe(*proxy, lambda row: row["event"] == "proxy_listening")
            extra = ["--via-port", proxy_ready["port"]]
        send = ["send", "--file", source, "--port", port, "--window", window, "--rto-ms", 300,
                "--state-dir", state, *extra]
        stopped_at = None
        before = {"confirmed": 0, "session": None}
        if interrupt:
            with child(directory, "sender-before-interruption", *send) as initial:
                before = observe(*initial, lambda r: r["event"] == "progress" and r["confirmed"] >= SIZE // 4,
                                 timeout=90)
                initial[0].kill()
                initial[0].wait(timeout=5)
                stopped_at = time.time()
                send.append("--resume")
        with child(directory, "sender", *send) as (process, log, console):
            if process.wait(timeout=110) != 0:
                raise RuntimeError(f"{directory.name} 的发送端异常退出，详见 {console}")
            final = next((row for row in records(log) if row["event"] == "complete"), None)
            if final is None:
                raise RuntimeError(f"缺少完整传输记录：{log}")
        received_hash = file_sha256(output / final["output"])
        if received_hash != final["sha256"] or received_hash != file_sha256(source):
            raise RuntimeError(f"{directory.name} 的落盘文件 SHA-256 不一致")
        if interrupt and (final["session"] != before["session"]
                          or not before["confirmed"] <= final["resume_bytes"] < SIZE):
            raise RuntimeError("重启后没有从原会话的非零位置继续")
        faults = Counter(row["event"] for row in records(proxy[1])) if proxy is not None else Counter()
        receiver_events = Counter(row["event"] for row in records(receiver[1]))
        row = {key: final[key] for key in ("window", "rto_ms", "total", "elapsed_s", "throughput_mib_s",
                                          "retransmissions", "resume_chunk", "resume_bytes", "sha256", "session")}
        return dict(scenario=directory.name, **row, sha256_match=True, injected_drops=faults["drop"],
                    delayed_for_reordering=faults["reorder_delay"], injected_duplicates=faults["duplicate_fault"],
                    receiver_buffered=receiver_events["buffered"], receiver_duplicates=receiver_events["duplicate"],
                    confirmed_before_kill=before["confirmed"],
                    restart_to_complete_s=round(final["unix_s"] - stopped_at, 6) if interrupt else None,
                    receiver_sha256=received_hash)


def write_report(directory: Path, rows: list[dict]) -> None:
    with (directory / "summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (directory / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# Project 2 UDP 弱网实验", "", "## 环境与方法", "",
             f"- {platform.system()} 本机环回，发送、注入器和接收为独立进程。Python {sys.version.split()[0]}。",
             f"- 同一个 {SIZE:,} B 伪随机二进制样本，使用 Python `random.Random(20261126).randbytes({SIZE})` 生成。",
             "- 弱网参数为双向 3% 丢包、12 ms 基础单向延迟、12% 追加延迟制造乱序、8% 重复，种子 292。",
             "- 耗时从当次开始握手到收到校验结果，吞吐量按当次新增确认的数据量计算。表中重传只计 DATA。",
             "", "## 结果", "",
             "| 场景 | 窗口 | RTO ms | 完成时间 s | 平均吞吐 MiB/s | 数据重传 | 续传起点 | SHA-256 |",
             "|---|---:|---:|---:|---:|---:|---:|---|" ]
    for row in rows:
        lines.append(f"| {row['scenario']} | {row['window']} | {row['rto_ms']} | {row['elapsed_s']:.3f} |"
                     f" {row['throughput_mib_s']:.3f} | {row['retransmissions']} | {row['resume_chunk']} | 一致 |")
    fastest = max(rows[1:4], key=lambda row: row["throughput_mib_s"])
    recovery = rows[-1]
    lines.extend(["", "## 结果解释", "",
                  f"- 本轮弱网组中，窗口 {fastest['window']} 的平均吞吐量最高。更大的在途窗口可减少等待 ACK 的空转。"
                  "若累计 ACK 被缺失分片卡住，窗口仍要等 RTO；更大的窗口也可能缓存更多乱序分片。",
                  "- 各组使用相同随机种子。窗口改变了发送顺序和重试次数，随机流作用在实际经过的不同报文上。"
                  "每组本轮运行一次，结果反映此配置和主机，包含落盘和断点记录开销。",
                  f"- 首个发送进程确认 {recovery['confirmed_before_kill']:,} B 时触发终止。"
                  f"重启沿用会话 `{recovery['session']}`，从分片 {recovery['resume_chunk']}"
                  f"（{recovery['resume_bytes']:,} B）续传，重新计算落盘文件摘要并匹配源文件。"
                  f"终止后的恢复至完成过程用时 {recovery['restart_to_complete_s']:.3f} 秒。",
                  f"- 样本 SHA-256 为 `{rows[0]['sha256']}`。每个场景保留各进程的 JSONL 与标准输出。", ""])
    (directory / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("logs") / datetime.now().strftime("experiment-%Y%m%d-%H%M%S-%f"))
    directory = parser.parse_args().out.resolve()
    directory.mkdir(parents=True)
    rows = []
    specs = [("baseline-w16", 16, False, False), ("weak-w4", 4, True, False),
             ("weak-w16", 16, True, False), ("weak-w32", 32, True, False), ("restart-w16", 16, True, True)]
    with tempfile.TemporaryDirectory(prefix="project2-") as temp:
        scratch = Path(temp)
        sample = scratch / "observations.bin"
        sample.write_bytes(random.Random(20261126).randbytes(SIZE))
        for name, window, weak, interrupt in specs:
            print(f"Running {name} ...", flush=True)
            row = run_trial(directory / name, scratch / name, sample, window, weak, interrupt)
            rows.append(row)
            print(f"{name}: {row['elapsed_s']:.3f}s, {row['retransmissions']} retransmissions, "
                  f"resume chunk {row['resume_chunk']}, SHA-256 verified", flush=True)
    write_report(directory, rows)
    print(f"Report: {directory / 'report.md'}", flush=True)


if __name__ == "__main__":
    main()
