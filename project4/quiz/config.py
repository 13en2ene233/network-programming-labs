from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Config:
    host: str = '127.0.0.1'
    port: int = 9104
    database: Path = ROOT / 'data' / 'quiz.sqlite3'
    log_dir: Path = ROOT / 'logs' / 'server'
    reports_dir: Path = ROOT / 'logs' / 'experiments'
    frame_timeout: float = 5
    heartbeat_interval: float = 5
    heartbeat_timeout: float = 15
    login_timeout: float = 10
    resume_seconds: float = 60
    write_timeout: float = 3
    queue_frames: int = 128
    queue_bytes: int = 256 * 1024
    socket_send_bytes: int = 65536
    question_seconds: float = 45
    answer_seconds: float = 8
    reveal_seconds: float = 3
    questions_per_match: int = 10
    requests_per_second: int = 30
    max_connections: int = 150
    max_rooms: int = 30
    max_members: int = 20
