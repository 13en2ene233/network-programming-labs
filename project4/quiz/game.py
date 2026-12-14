"""Synchronous, deterministic quiz state machine.

The room core serializes calls. Every time argument is a monotonic timestamp;
this module never reads clocks, sends messages, or writes to the database.
"""

from copy import deepcopy
from math import isfinite

from quiz.errors import AppError


class QuizMatch:
    def __init__(
        self, match_id, mode, host_id, players, questions, now,
        question_seconds=45, answer_seconds=8, reveal_seconds=3,
    ):
        if mode not in ("manual", "auto"):
            raise AppError("INVALID_MATCH", "请选择人工主持或自动模式。")
        if any(not isinstance(player, str) or not player.strip() for player in players):
            raise AppError("INVALID_MATCH", "参赛者身份无效。")
        contestants = list(dict.fromkeys(
            player for player in players if mode != "manual" or player != host_id
        ))
        if len(contestants) < 2:
            raise AppError("INVALID_MATCH", "比赛至少需要两名参赛者，人工主持人不计入人数。")
        if len(questions) != 10 or len({question["id"] for question in questions}) != 10:
            raise AppError("INVALID_MATCH", "每场比赛需要十道不重复的题目。")
        for duration in (question_seconds, answer_seconds, reveal_seconds):
            if type(duration) not in (int, float) or not isfinite(duration) or duration <= 0:
                raise AppError("INVALID_MATCH", "比赛计时必须是有限的正数。")
        self.match_id = match_id
        self.mode = mode
        self.host_id = host_id
        self.status = "RUNNING"
        self._reason = None
        self._players = contestants
        self._active = set(self._players)
        self._questions = deepcopy(questions)
        self._question_seconds = question_seconds
        self._answer_seconds = answer_seconds
        self._reveal_seconds = reveal_seconds
        self._scores = {player: 0 for player in self._players}
        self._correct = {player: 0 for player in self._players}
        self._attempt_counts = {player: 0 for player in self._players}
        self._rounds = []
        self._index = -1
        self._now = now
        self._start_round(now)

    def _start_round(self, now):
        self._index += 1
        self._round_id = f"{self.match_id}:{self._index + 1}"
        self._question = self._questions[self._index]
        self._question_deadline = now + self._question_seconds
        self._phase = "BUZZ_OPEN"
        self._holder = None
        self._attempt = None
        self._answer_deadline = None
        self._reveal_deadline = None
        self._eliminated = set()
        self._last_result = None
        self._round = {
            "round_id": self._round_id,
            "round_index": self._index + 1,
            "question_id": self._question["id"],
            "question_version": self._question["version"],
            "question": deepcopy(self._question),
            "started_at": now,
            "question_deadline": self._question_deadline,
            "ended_at": None,
            "status": "RUNNING",
            "reason": None,
            "winner_id": None,
            "attempts": [],
        }
        self._rounds.append(self._round)

    def _eligible(self):
        return [
            player for player in self._players
            if player in self._active and player not in self._eliminated
        ]

    def _finish_attempt(self, outcome, now, answer_index=None):
        player = self._holder
        self._attempt.update({
            "answered_at": now,
            "answer_index": answer_index,
            "correct": outcome == "correct",
            "outcome": outcome,
        })
        self._attempt_counts[player] += 1
        if outcome == "correct":
            self._scores[player] += 10
            self._correct[player] += 1
        else:
            self._eliminated.add(player)
        self._holder = None
        self._attempt = None
        self._answer_deadline = None
        return player

    def _reveal(self, reason, now, winner=None):
        self._phase = "REVEAL"
        self._reveal_deadline = now + self._reveal_seconds
        self._last_result = {
            "answer_index": self._question["answer_index"],
            "explanation": self._question["explanation"],
            "winner_id": winner,
            "reason": reason,
        }
        self._round.update({
            "ended_at": now,
            "status": "RESOLVED",
            "reason": reason,
            "winner_id": winner,
        })

    def _reopen(self, now):
        if self._eligible():
            self._phase = "BUZZ_OPEN"
        else:
            self._reveal("no_eligible_players", now)

    def _next_round(self, now):
        if self._index + 1 == len(self._questions):
            self.status = "COMPLETED"
            self._reason = "finished"
        else:
            self._start_round(now)

    def _advance_time(self, now):
        if self.status != "RUNNING":
            return False
        self._now = now
        changed = False
        # Total question expiry wins even if both deadlines passed between ticks.
        if self._phase != "REVEAL" and now >= self._question_deadline:
            if self._holder is not None:
                self._finish_attempt("question_timeout", self._question_deadline)
            self._reveal("question_timeout", self._question_deadline)
            changed = True
        elif self._phase == "ANSWERING" and now >= self._answer_deadline:
            expired_at = self._answer_deadline
            self._finish_attempt("answer_timeout", expired_at)
            self._reopen(expired_at)
            changed = True
        if (
            self._phase == "REVEAL" and self.mode == "auto"
            and now >= self._reveal_deadline
        ):
            # A delayed scheduler starts the next question now: it still gets
            # a full question interval instead of silently skipping questions.
            self._next_round(now)
            changed = True
        return changed

    def command(self, action, user_id, payload, now):
        self._advance_time(now)
        if self.status != "RUNNING":
            raise AppError("MATCH_NOT_RUNNING", "比赛已结束。")
        if action not in {"BUZZ", "ANSWER", "NEXT"}:
            raise AppError("UNKNOWN_ACTION", "不支持的比赛操作。")
        if payload.get("round_id") != self._round_id:
            raise AppError("STALE_ROUND", "题目已更新，请同步最新状态。")
        if action == "NEXT":
            if self.mode != "manual":
                raise AppError("INVALID_MODE", "自动模式由服务器推进题目。")
            if user_id != self.host_id:
                raise AppError("HOST_ONLY", "只有主持人可以推进题目。")
            if self._phase != "REVEAL":
                raise AppError("INVALID_PHASE", "请等待本题结算。")
            self._next_round(now)
            return True
        if action == "BUZZ":
            if user_id not in self._eligible():
                raise AppError("NOT_ELIGIBLE", "你当前没有本题抢答资格。")
            if self._phase == "ANSWERING":
                raise AppError("ALREADY_BUZZED", "已有玩家获得答题权。")
            if self._phase != "BUZZ_OPEN":
                raise AppError("INVALID_PHASE", "本题已结算，请等待下一题。")
            self._holder = user_id
            self._phase = "ANSWERING"
            self._answer_deadline = min(now + self._answer_seconds, self._question_deadline)
            self._attempt = {
                "user_id": user_id,
                "buzzed_at": now,
                "answer_deadline": self._answer_deadline,
                "answered_at": None,
                "answer_index": None,
                "correct": None,
                "outcome": "pending",
            }
            self._round["attempts"].append(self._attempt)
            return True
        if self._phase != "ANSWERING":
            raise AppError("INVALID_PHASE", "当前不在答题阶段。")
        if self._holder != user_id:
            raise AppError("NOT_HOLDER", "只有获得答题权的玩家可以作答。")
        answer = payload.get("answer_index")
        if type(answer) is not int or not 0 <= answer < 4:
            raise AppError("INVALID_ANSWER", "请选择一个有效选项。")
        if answer == self._question["answer_index"]:
            winner = self._finish_attempt("correct", now, answer)
            self._reveal("correct", now, winner)
        else:
            self._finish_attempt("wrong", now, answer)
            self._reopen(now)
        return True

    def tick(self, now, online_users, host_disconnected_at=None):
        if self.status != "RUNNING":
            return False
        self._now = now
        if (
            self.mode == "manual" and host_disconnected_at is not None
            and now - host_disconnected_at >= 60
        ):
            return self.interrupt("host_disconnected")
        # Ordinary disconnection does not remove eligibility. The core owns the
        # reconnect window; only an explicit departure removes a contestant.
        return self._advance_time(now)

    def remove_player(self, user_id, now):
        if self.status != "RUNNING":
            return False
        self._now = now
        if self.mode == "manual" and user_id == self.host_id:
            return self.interrupt("host_left")
        changed = self._advance_time(now)
        if self.status != "RUNNING" or user_id not in self._active:
            return changed
        self._active.remove(user_id)
        if self._holder == user_id:
            self._finish_attempt("left", now)
            self._phase = "BUZZ_OPEN"
        if not self._active:
            return self.interrupt("all_players_left")
        if self._phase != "REVEAL" and self._holder is None:
            self._reopen(now)
        return True

    def interrupt(self, reason):
        if self.status != "RUNNING":
            return False
        if self._holder is not None:
            self._finish_attempt("interrupted", self._now)
        if self._round["status"] == "RUNNING":
            self._round.update({
                "status": "INTERRUPTED", "ended_at": self._now, "reason": reason,
            })
        self.status = "INTERRUPTED"
        self._reason = reason
        return True

    def public(self, now, user_id):
        live_question = self.status == "RUNNING" and self._phase != "REVEAL"
        remaining = max(0, self._question_deadline - now) if live_question else 0
        answer_remaining = (
            max(0, self._answer_deadline - now)
            if live_question and self._holder is not None else 0
        )
        return {
            "match_id": self.match_id,
            "mode": self.mode,
            "status": self.status,
            "round_id": self._round_id,
            "round_index": self._index + 1,
            "total_questions": len(self._questions),
            "phase": self._phase,
            "question": {
                "prompt": self._question["prompt"],
                "options": list(self._question["options"]),
                "category": self._question["category"],
            },
            "holder_id": self._holder,
            "eligible": self._eligible() if live_question else [],
            "remaining_ms": int(remaining * 1000),
            "answer_remaining_ms": int(answer_remaining * 1000),
            "scores": dict(self._scores),
            "last_result": deepcopy(self._last_result) if self._phase == "REVEAL" else None,
            "players": list(self._players),
        }

    def result(self):
        players = []
        for player in self._players:
            score = self._scores[player]
            rank = 1 + sum(other > score for other in self._scores.values())
            players.append({
                "user_id": player,
                "score": score,
                "correct": self._correct[player],
                "attempts": self._attempt_counts[player],
                "rank": rank,
                "winner": self.status == "COMPLETED" and rank == 1,
            })
        return {
            "status": self.status, "reason": self._reason,
            "players": players, "rounds": deepcopy(self._rounds),
        }
