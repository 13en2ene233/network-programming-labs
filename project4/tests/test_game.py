"""Pure game rules use explicit monotonic timestamps, never real sleeps."""

import copy

import pytest

from quiz.errors import AppError


def questions():
    return [
        {
            "id": f"q{i}", "version": 1, "category": "网络基础",
            "prompt": f"第{i + 1}题", "options": ["A", "B", "C", "D"],
            "answer_index": i % 4, "explanation": f"解析{i + 1}", "active": True,
        }
        for i in range(10)
    ]


def match(mode="auto", players=None, **kwargs):
    from quiz.game import QuizMatch

    return QuizMatch(
        "match-1", mode, "host", players or ["host", "alice", "bob"],
        questions(), 100.0, **kwargs,
    )


def command(game, action, user, now, **payload):
    payload.setdefault("round_id", game.public(now, user)["round_id"])
    return game.command(action, user, payload, now)


def error(code, operation):
    with pytest.raises(AppError) as caught:
        operation()
    assert caught.value.code == code


def test_only_current_question_is_public_and_manual_host_is_excluded():
    game = match("manual")
    state = game.public(100.0, "host")
    assert state["players"] == ["alice", "bob"]
    assert state["scores"] == {"alice": 0, "bob": 0}
    assert state["eligible"] == ["alice", "bob"]
    assert state["question"] == {
        "prompt": "第1题", "options": ["A", "B", "C", "D"], "category": "网络基础",
    }
    assert state["last_result"] is None
    assert state["remaining_ms"] == 45000
    assert state["total_questions"] == 10
    assert state["round_index"] == 1
    error("NOT_ELIGIBLE", lambda: command(game, "BUZZ", "host", 101))


def test_first_buzz_owns_answer_and_rejects_other_or_repeated_buzz():
    game = match()
    assert command(game, "BUZZ", "host", 102)
    error("ALREADY_BUZZED", lambda: command(game, "BUZZ", "alice", 102))
    error("ALREADY_BUZZED", lambda: command(game, "BUZZ", "host", 102))
    error("NOT_HOLDER", lambda: command(game, "ANSWER", "bob", 103, answer_index=0))
    state = game.public(104, "bob")
    assert state["phase"] == "ANSWERING"
    assert state["holder_id"] == "host"
    assert state["answer_remaining_ms"] == 6000


def test_wrong_answer_eliminates_only_holder_and_correct_answer_awards_once():
    game = match()
    command(game, "BUZZ", "alice", 101)
    command(game, "ANSWER", "alice", 102, answer_index=1)
    state = game.public(102, "alice")
    assert state["phase"] == "BUZZ_OPEN"
    assert state["holder_id"] is None
    assert state["eligible"] == ["host", "bob"]
    assert state["remaining_ms"] == 43000
    assert state["last_result"] is None
    error("NOT_ELIGIBLE", lambda: command(game, "BUZZ", "alice", 103))
    command(game, "BUZZ", "bob", 104)
    command(game, "ANSWER", "bob", 105, answer_index=0)
    state = game.public(105, "bob")
    assert state["scores"] == {"host": 0, "alice": 0, "bob": 10}
    assert state["phase"] == "REVEAL"
    assert state["last_result"] == {
        "answer_index": 0, "explanation": "解析1", "winner_id": "bob", "reason": "correct",
    }
    error("INVALID_PHASE", lambda: command(game, "ANSWER", "bob", 106, answer_index=0))
    players = {row["user_id"]: row for row in game.result()["players"]}
    assert players["alice"]["attempts"] == 1
    assert players["bob"]["attempts"] == 1
    assert players["bob"]["correct"] == 1
    assert players["bob"]["score"] == 10


def test_answer_timeout_reopens_without_resetting_total_deadline():
    game = match()
    command(game, "BUZZ", "alice", 105)
    assert game.tick(113, {"host", "alice", "bob"})
    state = game.public(113, "alice")
    assert state["phase"] == "BUZZ_OPEN"
    assert state["remaining_ms"] == 32000
    assert state["eligible"] == ["host", "bob"]
    error("NOT_ELIGIBLE", lambda: command(game, "BUZZ", "alice", 114))
    command(game, "BUZZ", "bob", 114)
    assert game.public(114, "bob")["answer_remaining_ms"] == 8000
    attempt = game.result()["rounds"][0]["attempts"][0]
    assert attempt["outcome"] == "answer_timeout"
    assert attempt["answered_at"] == 113
    assert attempt["answer_index"] is None
    assert attempt["correct"] is False


def test_answer_exactly_at_eight_second_boundary_is_rejected():
    game = match()
    command(game, "BUZZ", "alice", 101)
    error("INVALID_PHASE", lambda: command(game, "ANSWER", "alice", 109, answer_index=0))
    assert game.public(109, "alice")["scores"]["alice"] == 0
    assert "alice" not in game.public(109, "alice")["eligible"]


@pytest.mark.parametrize("now", [145, 147])
def test_question_deadline_precedes_late_answer_and_caps_answer_time(now):
    game = match()
    command(game, "BUZZ", "alice", 144)
    assert game.public(144, "alice")["answer_remaining_ms"] == 1000
    error("INVALID_PHASE", lambda: command(game, "ANSWER", "alice", now, answer_index=0))
    state = game.public(now, "alice")
    assert state["phase"] == "REVEAL"
    assert state["scores"]["alice"] == 0
    assert state["last_result"]["reason"] == "question_timeout"
    attempt = game.result()["rounds"][0]["attempts"][0]
    assert attempt["outcome"] == "question_timeout"
    assert attempt["answered_at"] == 145


def test_total_timeout_has_precedence_even_when_answer_timer_also_passed():
    game = match("manual")
    command(game, "BUZZ", "alice", 101)
    game.tick(145, {"alice", "bob"})
    assert game.public(145, "alice")["last_result"]["reason"] == "question_timeout"
    assert game.result()["rounds"][0]["attempts"][0]["outcome"] == "question_timeout"


def test_question_timeout_without_holder_reveals_answer_without_attempts():
    game = match("manual")
    assert game.tick(145, {"alice", "bob"})
    assert game.public(145, "alice")["last_result"]["winner_id"] is None
    assert game.result()["rounds"][0]["attempts"] == []


def test_all_failed_players_reveal_without_waiting_for_total_timeout():
    game = match("manual")
    command(game, "BUZZ", "alice", 101)
    command(game, "ANSWER", "alice", 102, answer_index=1)
    command(game, "BUZZ", "bob", 103)
    game.tick(111, {"alice", "bob"})
    state = game.public(111, "alice")
    assert state["phase"] == "REVEAL"
    assert state["eligible"] == []
    assert state["last_result"]["reason"] == "no_eligible_players"


def test_auto_reveal_lasts_three_seconds_then_resets_eligibility_and_round_id():
    game = match()
    old_round = game.public(100, "alice")["round_id"]
    command(game, "BUZZ", "alice", 101)
    command(game, "ANSWER", "alice", 102, answer_index=0)
    assert game.tick(104.999, {"host", "alice", "bob"}) is False
    assert game.tick(105, {"host", "alice", "bob"})
    state = game.public(105, "alice")
    assert state["round_index"] == 2
    assert state["round_id"] != old_round
    assert state["eligible"] == ["host", "alice", "bob"]
    assert state["phase"] == "BUZZ_OPEN"
    assert state["last_result"] is None
    assert state["remaining_ms"] == 45000
    error("STALE_ROUND", lambda: command(game, "BUZZ", "bob", 106, round_id=old_round))


def test_manual_next_is_host_only_and_requires_reveal():
    game = match("manual")
    error("INVALID_PHASE", lambda: command(game, "NEXT", "host", 101))
    command(game, "BUZZ", "alice", 102)
    command(game, "ANSWER", "alice", 103, answer_index=0)
    assert game.tick(200, {"alice", "bob"}) is False
    assert game.public(200, "host")["round_index"] == 1
    error("HOST_ONLY", lambda: command(game, "NEXT", "alice", 200))
    assert command(game, "NEXT", "host", 201)
    assert game.public(201, "host")["round_index"] == 2


def test_auto_mode_disallows_manual_next_even_for_host():
    game = match()
    command(game, "BUZZ", "host", 101)
    command(game, "ANSWER", "host", 102, answer_index=0)
    error("INVALID_MODE", lambda: command(game, "NEXT", "host", 103))


@pytest.mark.parametrize("answer", [True, False, -1, 4, "0", 0.0, None, [], {}])
def test_invalid_answer_values_do_not_consume_answer_chance(answer):
    game = match()
    command(game, "BUZZ", "alice", 101)
    error("INVALID_ANSWER", lambda: command(game, "ANSWER", "alice", 102, answer_index=answer))
    assert game.public(102, "alice")["holder_id"] == "alice"
    assert game.result()["players"][1]["attempts"] == 0
    command(game, "ANSWER", "alice", 103, answer_index=0)
    assert game.public(103, "alice")["scores"]["alice"] == 10


def test_spectator_and_missing_round_are_rejected():
    game = match()
    error("NOT_ELIGIBLE", lambda: command(game, "BUZZ", "spectator", 101))
    error("STALE_ROUND", lambda: game.command("BUZZ", "alice", {}, 101))
    error("UNKNOWN_ACTION", lambda: command(game, "SCORE", "alice", 101, score=999))


def test_removing_holder_eliminates_only_that_player_permanently():
    game = match()
    command(game, "BUZZ", "alice", 101)
    assert game.remove_player("alice", 102)
    state = game.public(102, "bob")
    assert state["phase"] == "BUZZ_OPEN"
    assert state["eligible"] == ["host", "bob"]
    assert game.remove_player("alice", 103) is False
    error("NOT_ELIGIBLE", lambda: command(game, "BUZZ", "alice", 103))
    command(game, "BUZZ", "bob", 104)
    command(game, "ANSWER", "bob", 105, answer_index=0)
    game.tick(108, {"host", "bob"})
    assert game.public(108, "bob")["eligible"] == ["host", "bob"]
    assert game.result()["rounds"][0]["attempts"][0]["outcome"] == "left"


def test_all_explicitly_left_interrupt_but_offline_alone_does_not():
    game = match()
    assert game.tick(101, set()) is False
    assert game.status == "RUNNING"
    game.remove_player("host", 102)
    game.remove_player("alice", 103)
    game.remove_player("bob", 104)
    assert game.status == "INTERRUPTED"
    assert game.result()["reason"] == "all_players_left"
    assert all(not row["winner"] for row in game.result()["players"])


def test_manual_host_exit_interrupts_and_host_disconnect_has_sixty_second_grace():
    game = match("manual")
    assert game.tick(159.999, {"alice", "bob"}, host_disconnected_at=100)
    assert game.status == "RUNNING"
    assert game.tick(160, {"alice", "bob"}, host_disconnected_at=100)
    assert game.status == "INTERRUPTED"
    assert game.result()["reason"] == "host_disconnected"
    other = match("manual")
    assert other.remove_player("host", 101)
    assert other.status == "INTERRUPTED"
    assert other.result()["reason"] == "host_left"


def test_manual_host_reconnect_cancels_grace_and_auto_host_has_no_special_grace():
    manual = match("manual")
    manual.tick(159, {"alice", "bob"}, host_disconnected_at=100)
    manual.tick(200, {"alice", "bob"}, host_disconnected_at=None)
    assert manual.status == "RUNNING"
    auto = match()
    auto.tick(160, {"alice", "bob"}, host_disconnected_at=100)
    assert auto.status == "RUNNING"
    auto.remove_player("host", 161)
    assert auto.status == "RUNNING"


def test_ten_questions_finish_once_with_tied_first_place_and_audit():
    game = match()
    now = 100
    for index in range(10):
        player = "alice" if index % 2 == 0 else "bob"
        command(game, "BUZZ", player, now + 1)
        command(game, "ANSWER", player, now + 2, answer_index=index % 4)
        game.tick(now + 5, {"host", "alice", "bob"})
        now += 5
    assert game.status == "COMPLETED"
    result = game.result()
    rows = {row["user_id"]: row for row in result["players"]}
    assert rows["alice"] == {"user_id": "alice", "score": 50, "correct": 5, "attempts": 5, "rank": 1, "winner": True}
    assert rows["bob"] == {"user_id": "bob", "score": 50, "correct": 5, "attempts": 5, "rank": 1, "winner": True}
    assert rows["host"]["rank"] == 3
    assert rows["host"]["winner"] is False
    assert len(result["rounds"]) == 10
    first = result["rounds"][0]
    assert first["question_id"] == "q0"
    assert first["question_version"] == 1
    assert first["question"]["answer_index"] == 0
    assert first["winner_id"] == "alice"
    assert first["started_at"] == 100
    assert first["question_deadline"] == 145
    assert first["ended_at"] == 102
    assert first["attempts"][0]["outcome"] == "correct"
    assert first["attempts"][0]["answer_index"] == 0
    assert game.tick(1000, set()) is False
    assert game.interrupt("too_late") is False
    assert game.result() == result
    error("MATCH_NOT_RUNNING", lambda: command(game, "BUZZ", "alice", 1000))


def test_manual_final_next_completes_and_zero_score_ties_are_winners():
    game = match("manual")
    for i in range(10):
        game.tick(145 + i * 46, {"alice", "bob"})
        command(game, "NEXT", "host", 146 + i * 46)
    assert game.status == "COMPLETED"
    assert all(row["rank"] == 1 and row["winner"] for row in game.result()["players"])


def test_snapshot_inputs_and_return_values_cannot_mutate_engine():
    from quiz.game import QuizMatch

    source = questions()
    game = QuizMatch("safe", "auto", "host", ["host", "alice"], source, 100)
    source[0]["answer_index"] = 3
    source[0]["options"][0] = "恶意修改"
    state = game.public(100, "alice")
    state["question"]["options"][0] = "覆盖"
    state["eligible"].clear()
    state["scores"]["alice"] = 999
    copied_result = game.result()
    copied_result["rounds"][0]["question"]["answer_index"] = 3
    command(game, "BUZZ", "alice", 101)
    command(game, "ANSWER", "alice", 102, answer_index=0)
    assert game.public(102, "alice")["scores"]["alice"] == 10
    assert game.public(102, "alice")["question"]["options"][0] == "A"


def test_interrupt_finalizes_pending_attempt_and_is_idempotent():
    game = match()
    command(game, "BUZZ", "alice", 101)
    assert game.interrupt("server_shutdown")
    frozen = copy.deepcopy(game.result())
    assert frozen["status"] == "INTERRUPTED"
    assert frozen["rounds"][0]["attempts"][0]["outcome"] == "interrupted"
    assert game.interrupt("replacement") is False
    assert game.tick(200, {"alice"}) is False
    assert game.remove_player("alice", 201) is False
    assert game.result() == frozen


@pytest.mark.parametrize("count", [0, 1, 9, 11])
def test_constructor_requires_ten_question_snapshots(count):
    from quiz.game import QuizMatch

    bank = questions() + [{**questions()[0], "id": "q10"}]
    error("INVALID_MATCH", lambda: QuizMatch("m", "auto", "host", ["host", "alice"], bank[:count], 100))


def test_constructor_rejects_duplicate_questions_even_across_versions():
    from quiz.game import QuizMatch

    bank = questions()
    bank[9]["id"] = bank[0]["id"]
    bank[9]["version"] = 2
    error("INVALID_MATCH", lambda: QuizMatch("m", "auto", "host", ["host", "alice"], bank, 100))


@pytest.mark.parametrize("mode,players", [
    ("auto", ["host"]), ("auto", ["host", "host"]),
    ("manual", ["host", "alice"]), ("auto", ["host", ""]),
    ("unknown", ["host", "alice"]),
])
def test_constructor_rejects_unplayable_participant_configuration(mode, players):
    from quiz.game import QuizMatch

    error("INVALID_MATCH", lambda: QuizMatch("m", mode, "host", players, questions(), 100))


@pytest.mark.parametrize("parameter", ["question_seconds", "answer_seconds", "reveal_seconds"])
@pytest.mark.parametrize("duration", [0, -1, True, float("inf"), float("nan"), "45"])
def test_constructor_rejects_invalid_clock_durations(parameter, duration):
    error("INVALID_MATCH", lambda: match(**{parameter: duration}))
