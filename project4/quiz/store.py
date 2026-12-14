"""Synchronous, thread-safe SQLite persistence for quiz accounts and results.

Password work must be called from a worker thread by the asynchronous core.
Every multi-row mutation uses BEGIN IMMEDIATE and one commit, including result
finalization. Long-term totals are derived from immutable completed match rows.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
import uuid

from argon2 import PasswordHasher, Type
from argon2.exceptions import VerificationError

from .errors import AppError
from .questions import builtin_questions


def _now_ms():
    return int(time.time() * 1000)


def _json(value):
    try:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AppError("INVALID_FIELD", "数据格式无效") from exc


def _text(value, name, limit, *, minimum=1, multiline=False, normalize=False):
    if not isinstance(value, str):
        raise AppError("INVALID_FIELD", f"{name}必须是文字")
    value = (unicodedata.normalize("NFKC", value) if normalize else value).strip()
    if not minimum <= len(value) <= limit:
        raise AppError("INVALID_FIELD", f"{name}长度应为 {minimum}–{limit} 个字符")
    if any(unicodedata.category(c).startswith("C") and
           not (multiline and c in "\n\t") for c in value):
        raise AppError("INVALID_FIELD", f"{name}包含不可用字符")
    return value


def _username(value):
    value = _text(value, "用户名", 32, minimum=3, normalize=True).casefold()
    if re.fullmatch(r"[a-z0-9_]{3,32}", value) is None:
        raise AppError("INVALID_FIELD", "用户名限 3–32 位英文字母、数字或下划线")
    return value


def _password(value):
    if not isinstance(value, str) or not 8 <= len(value) <= 128:
        raise AppError("INVALID_FIELD", "密码长度应为 8–128 个字符")
    return value


def _question(payload):
    if not isinstance(payload, dict):
        raise AppError("INVALID_FIELD", "题目格式无效")
    options = payload.get("options")
    if not isinstance(options, list) or len(options) != 4:
        raise AppError("INVALID_FIELD", "每道题必须有四个选项")
    options = [_text(option, "选项", 500, multiline=True) for option in options]
    if len(set(options)) != 4:
        raise AppError("INVALID_FIELD", "四个选项不得重复")
    answer = payload.get("answer_index")
    if type(answer) is not int or not 0 <= answer <= 3:
        raise AppError("INVALID_FIELD", "正确答案必须是 0–3 的整数")
    active = payload.get("active", True)
    if type(active) is not bool:
        raise AppError("INVALID_FIELD", "题目启用状态必须是布尔值")
    return {
        "category": _text(payload.get("category"), "分类", 40),
        "prompt": _text(payload.get("prompt"), "题干", 2000, multiline=True),
        "options": options, "answer_index": answer,
        "explanation": _text(payload.get("explanation"), "解析", 3000, multiline=True),
        "active": active,
    }


class Store:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, timeout=15, check_same_thread=False,
                                   isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA busy_timeout = 15000")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._hasher = PasswordHasher(time_cost=2, memory_cost=19456,
                                      parallelism=1, type=Type.ID)
        self._dummy_hash = self._hasher.hash(secrets.token_urlsafe(24))
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                nickname TEXT NOT NULL,
                nickname_key TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('player', 'admin')),
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS question_versions (
                question_id TEXT NOT NULL,
                version INTEGER NOT NULL,
                category TEXT NOT NULL,
                prompt TEXT NOT NULL,
                options_json TEXT NOT NULL,
                answer_index INTEGER NOT NULL CHECK(answer_index BETWEEN 0 AND 3),
                explanation TEXT NOT NULL,
                active INTEGER NOT NULL CHECK(active IN (0, 1)),
                PRIMARY KEY(question_id, version)
            );
            CREATE TABLE IF NOT EXISTS matches (
                match_id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL,
                mode TEXT NOT NULL CHECK(mode IN ('auto', 'manual')),
                host_id TEXT NOT NULL REFERENCES users(id),
                status TEXT NOT NULL CHECK(status IN ('RUNNING', 'COMPLETED', 'INTERRUPTED')),
                players_json TEXT NOT NULL,
                questions_json TEXT NOT NULL,
                result_json TEXT,
                created_at INTEGER NOT NULL,
                finished_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS match_players (
                match_id TEXT NOT NULL REFERENCES matches(match_id),
                user_id TEXT NOT NULL REFERENCES users(id),
                score INTEGER NOT NULL DEFAULT 0,
                correct INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                rank INTEGER,
                winner INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(match_id, user_id)
            );
            CREATE INDEX IF NOT EXISTS match_players_user ON match_players(user_id);
        """)
        with self._transaction():
            if not self._db.execute("SELECT 1 FROM question_versions LIMIT 1").fetchone():
                for question in builtin_questions():
                    self._insert_question(question)

    @contextmanager
    def _transaction(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    @staticmethod
    def _public_user(row):
        return {key: row[key] for key in ("id", "username", "nickname", "role")}

    def create_user(self, username, nickname, password, role="player"):
        username = _username(username)
        nickname = _text(nickname, "昵称", 24, normalize=True)
        password = _password(password)
        if role not in ("player", "admin"):
            raise AppError("INVALID_FIELD", "账户角色无效")
        password_hash = self._hasher.hash(password)
        user = {"id": uuid.uuid4().hex, "username": username,
                "nickname": nickname, "role": role}
        with self._transaction():
            if self._db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise AppError("USERNAME_TAKEN", "用户名已被使用")
            if self._db.execute("SELECT 1 FROM users WHERE nickname_key = ?",
                                (nickname.casefold(),)).fetchone():
                raise AppError("NICKNAME_TAKEN", "昵称已被使用")
            self._db.execute("INSERT INTO users VALUES (?, ?, ?, ?, ?, ?, ?)",
                             (user["id"], username, nickname, nickname.casefold(),
                              password_hash, role, _now_ms()))
        return user

    def authenticate(self, username, password):
        try:
            username = _username(username)
            _password(password)
        except AppError:
            raise AppError("AUTH_FAILED", "用户名或密码错误") from None
        with self._lock:
            row = self._db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        password_hash = row["password_hash"] if row else self._dummy_hash
        try:
            verified = self._hasher.verify(password_hash, password)
        except VerificationError:
            verified = False
        if not row or not verified:
            raise AppError("AUTH_FAILED", "用户名或密码错误")
        if self._hasher.check_needs_rehash(password_hash):
            updated_hash = self._hasher.hash(password)
            with self._transaction():
                self._db.execute("UPDATE users SET password_hash = ? WHERE id = ? AND password_hash = ?",
                                 (updated_hash, row["id"], password_hash))
        return self._public_user(row)

    @staticmethod
    def _question_row(row):
        return {"id": row["question_id"], "version": row["version"],
                "category": row["category"], "prompt": row["prompt"],
                "options": json.loads(row["options_json"]), "answer_index": row["answer_index"],
                "explanation": row["explanation"], "active": bool(row["active"])}

    def _insert_question(self, question):
        self._db.execute("INSERT INTO question_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (question["id"], question["version"], question["category"],
                          question["prompt"], _json(question["options"]), question["answer_index"],
                          question["explanation"], int(question["active"])))

    def list_questions(self, active_only=False, category=None):
        if type(active_only) is not bool:
            raise AppError("INVALID_FIELD", "筛选状态无效")
        clauses = ["q.version = (SELECT MAX(v.version) FROM question_versions v WHERE v.question_id = q.question_id)"]
        parameters = []
        if active_only:
            clauses.append("q.active = 1")
        if category:
            clauses.append("q.category = ?")
            parameters.append(_text(category, "分类", 40))
        with self._lock:
            rows = self._db.execute("SELECT q.* FROM question_versions q WHERE " +
                                    " AND ".join(clauses) + " ORDER BY q.question_id", parameters).fetchall()
        return [self._question_row(row) for row in rows]

    def categories(self):
        return sorted({q["category"] for q in self.list_questions(active_only=True)})

    def save_question(self, payload, question_id=None):
        question = _question(payload)
        if question_id is not None:
            question_id = _text(question_id, "题目编号", 128)
        with self._transaction():
            if question_id is None:
                question_id = uuid.uuid4().hex
                version = 1
            else:
                row = self._db.execute("SELECT MAX(version) AS version FROM question_versions WHERE question_id = ?",
                                       (question_id,)).fetchone()
                if row["version"] is None:
                    raise AppError("QUESTION_NOT_FOUND", "题目不存在")
                version = row["version"] + 1
            question = {"id": question_id, "version": version, **question}
            self._insert_question(question)
        return question

    def select_questions(self, category=None, count=10):
        if type(count) is not int or not 1 <= count <= 100:
            raise AppError("INVALID_FIELD", "抽题数量应为 1–100 的整数")
        questions = self.list_questions(active_only=True, category=category)
        if len(questions) < count:
            raise AppError("NOT_ENOUGH_QUESTIONS", f"该分类启用的题目不足 {count} 道")
        return secrets.SystemRandom().sample(questions, count)

    def create_match(self, match_id, room_id, mode, host_id, players, questions):
        match_id = _text(match_id, "比赛编号", 128)
        room_id = _text(room_id, "房间编号", 128)
        host_id = _text(host_id, "主持人编号", 128)
        if mode not in ("auto", "manual"):
            raise AppError("INVALID_FIELD", "比赛模式无效")
        if not isinstance(players, list) or not players:
            raise AppError("INVALID_FIELD", "比赛需要参赛者")
        if not isinstance(questions, list) or not questions:
            raise AppError("INVALID_FIELD", "比赛需要题目")
        user_ids = []
        for player in players:
            if not isinstance(player, dict):
                raise AppError("INVALID_FIELD", "参赛者格式无效")
            user_ids.append(_text(player.get("id"), "参赛者编号", 128))
        if len(set(user_ids)) != len(user_ids):
            raise AppError("INVALID_FIELD", "参赛者不能重复")
        snapshots = []
        for question in questions:
            validated = _question(question)
            question_id = _text(question.get("id"), "题目编号", 128)
            version = question.get("version")
            if type(version) is not int or version < 1:
                raise AppError("INVALID_FIELD", "题目版本无效")
            snapshots.append({"id": question_id, "version": version, **validated})
        if len({q["id"] for q in snapshots}) != len(snapshots):
            raise AppError("INVALID_FIELD", "同场比赛题目不能重复")
        with self._transaction():
            if self._db.execute("SELECT 1 FROM matches WHERE match_id = ?", (match_id,)).fetchone():
                raise AppError("MATCH_EXISTS", "比赛编号已存在")
            if not self._db.execute("SELECT 1 FROM users WHERE id = ?", (host_id,)).fetchone():
                raise AppError("USER_NOT_FOUND", "主持人账户不存在")
            public_players = []
            for user_id in user_ids:
                row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
                if row is None:
                    raise AppError("USER_NOT_FOUND", "参赛者账户不存在")
                public_players.append(self._public_user(row))
            self._db.execute("""INSERT INTO matches
                (match_id, room_id, mode, host_id, status, players_json, questions_json, created_at)
                VALUES (?, ?, ?, ?, 'RUNNING', ?, ?, ?)""",
                (match_id, room_id, mode, host_id, _json(public_players), _json(snapshots), _now_ms()))
            self._db.executemany("INSERT INTO match_players (match_id, user_id) VALUES (?, ?)",
                                 [(match_id, user_id) for user_id in user_ids])

    def finish_match(self, match_id, result):
        match_id = _text(match_id, "比赛编号", 128)
        with self._transaction():
            row = self._db.execute("SELECT status, questions_json FROM matches WHERE match_id = ?",
                                   (match_id,)).fetchone()
            if row is None:
                raise AppError("MATCH_NOT_FOUND", "比赛不存在")
            if row["status"] != "RUNNING":
                return False
            if not isinstance(result, dict) or result.get("status") not in ("COMPLETED", "INTERRUPTED"):
                raise AppError("INVALID_RESULT", "只能结算已完成或已中断的比赛")
            result = json.loads(_json(result))
            players = result.get("players")
            if not isinstance(players, list) or not isinstance(result.get("rounds"), list):
                raise AppError("INVALID_RESULT", "比赛结果格式无效")
            expected = {r["user_id"] for r in self._db.execute(
                "SELECT user_id FROM match_players WHERE match_id = ?", (match_id,)).fetchall()}
            ids = [p.get("user_id") for p in players if isinstance(p, dict)]
            if len(ids) != len(players) or any(not isinstance(i, str) for i in ids) or len(set(ids)) != len(ids) or set(ids) != expected:
                raise AppError("INVALID_RESULT", "结算参赛者与比赛记录不一致")
            for player in players:
                for key in ("score", "correct", "attempts", "rank"):
                    if type(player.get(key)) is not int or player[key] < (1 if key == "rank" else 0):
                        raise AppError("INVALID_RESULT", "比赛分数或排名无效")
                if player["correct"] > player["attempts"] or type(player.get("winner")) is not bool:
                    raise AppError("INVALID_RESULT", "比赛答题统计无效")
                self._db.execute("""UPDATE match_players SET score = ?, correct = ?, attempts = ?, rank = ?, winner = ?
                    WHERE match_id = ? AND user_id = ?""",
                    (player["score"], player["correct"], player["attempts"], player["rank"],
                     int(player["winner"]), match_id, player["user_id"]))
            self._db.execute("UPDATE matches SET status = ?, result_json = ?, finished_at = ? WHERE match_id = ?",
                             (result["status"], _json(result), _now_ms(), match_id))
        return True

    def mark_interrupted(self):
        """Only the owning service should invoke this once during startup."""
        with self._transaction():
            rows = self._db.execute("SELECT match_id, players_json FROM matches WHERE status = 'RUNNING'").fetchall()
            for row in rows:
                result = {"status": "INTERRUPTED", "reason": "服务器重启，比赛中断", "rounds": [],
                          "players": [{"user_id": p["id"], "score": 0, "correct": 0,
                                       "attempts": 0, "rank": 1, "winner": False}
                                      for p in json.loads(row["players_json"])]}
                self._db.execute("UPDATE matches SET status = 'INTERRUPTED', result_json = ?, finished_at = ? WHERE match_id = ?",
                                 (_json(result), _now_ms(), row["match_id"]))
        return len(rows)

    def history(self, user_id):
        user_id = _text(user_id, "用户编号", 128)
        with self._lock:
            # One read transaction keeps totals and rows consistent with concurrent completion.
            self._db.execute("BEGIN")
            try:
                totals = self._db.execute("""SELECT COUNT(*) AS matches,
                    COALESCE(SUM(p.winner), 0) AS wins, COALESCE(SUM(p.score), 0) AS points,
                    COALESCE(SUM(p.correct), 0) AS correct, COALESCE(SUM(p.attempts), 0) AS attempts
                    FROM match_players p JOIN matches m ON m.match_id = p.match_id
                    WHERE p.user_id = ? AND m.status = 'COMPLETED'""", (user_id,)).fetchone()
                rows = self._db.execute("""SELECT m.match_id, m.room_id, m.mode, m.status, m.created_at,
                    m.finished_at, m.result_json, p.score, p.correct, p.attempts, p.rank, p.winner
                    FROM match_players p JOIN matches m ON m.match_id = p.match_id
                    WHERE p.user_id = ? ORDER BY m.created_at DESC, m.rowid DESC LIMIT 50""", (user_id,)).fetchall()
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        matches = []
        for row in rows:
            match = dict(row)
            result = json.loads(match.pop("result_json")) if row["result_json"] else {}
            match["reason"] = result.get("reason", "")
            match["winner"] = bool(match["winner"])
            matches.append(match)
        return {"summary": {"matches": totals["matches"], "wins": totals["wins"], "points": totals["points"],
                            "accuracy": round(totals["correct"] / totals["attempts"] * 100, 2) if totals["attempts"] else 0.0},
                "matches": matches}

    def match_detail(self, match_id):
        match_id = _text(match_id, "比赛编号", 128)
        with self._lock:
            row = self._db.execute("SELECT * FROM matches WHERE match_id = ?", (match_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["players"] = json.loads(result.pop("players_json"))
        result["questions"] = json.loads(result.pop("questions_json"))
        result["result"] = json.loads(result.pop("result_json")) if row["result_json"] else None
        return result

    def close(self):
        with self._lock:
            self._db.close()
