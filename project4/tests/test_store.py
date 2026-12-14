"""Storage contracts: real SQLite, real password hashing, and persisted outcomes."""
import importlib.util
import json
from pathlib import Path
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from quiz.errors import AppError


def test_storage_module_exists():
    assert importlib.util.find_spec("quiz.store") is not None


@pytest.fixture
def tmp_path():
    """Keep real databases in a writable local directory without pytest chmod."""
    root = Path(__file__).resolve().parents[1] / "logs" / "tests"
    directory = root / ("store-" + uuid.uuid4().hex)
    directory.mkdir(parents=True)
    yield directory
    assert directory.resolve().is_relative_to(root.resolve())
    for child in directory.iterdir():
        child.unlink()
    directory.rmdir()


@pytest.fixture
def store(tmp_path):
    from quiz.store import Store

    instance = Store(tmp_path / "quiz.sqlite3")
    yield instance
    instance.close()


def make_users(store):
    return [store.create_user("alice", "小艾", "password123"),
            store.create_user("bobby", "小波", "password456")]


def completed_result(users):
    return {
        "status": "COMPLETED", "reason": "比赛结束", "rounds": [],
        "players": [
            {"user_id": users[0]["id"], "score": 20, "correct": 2,
             "attempts": 3, "rank": 1, "winner": True},
            {"user_id": users[1]["id"], "score": 10, "correct": 1,
             "attempts": 2, "rank": 2, "winner": False},
        ],
    }


def test_signup_normalizes_and_never_discloses_password(store):
    user = store.create_user(" ＡLICE ", " 小艾 ", "password123")
    assert user == {"id": user["id"], "username": "alice", "nickname": "小艾", "role": "player"}
    assert isinstance(user["id"], str)
    assert store.authenticate(" ALIce ", "password123") == user
    connection = sqlite3.connect(store.path)
    hashes = [row[0] for row in connection.execute("SELECT password_hash FROM users")]
    connection.close()
    assert hashes[0].startswith("$argon2id$")
    assert "password123" not in hashes[0]


def test_duplicate_username_and_nickname_are_rejected(store):
    store.create_user("alice", "Alice", "password123")
    for username, nickname in [("ＡLICE", "另一个"), ("bobby", " alice ")]:
        with pytest.raises(AppError) as error:
            store.create_user(username, nickname, "password123")
        assert error.value.code in {"USERNAME_TAKEN", "NICKNAME_TAKEN"}


@pytest.mark.parametrize("username,nickname,password,role", [
    ("ab", "小艾", "password123", "player"),
    ("a b", "小艾", "password123", "player"),
    ("alice", " ", "password123", "player"),
    ("alice", "小\n艾", "password123", "player"),
    ("alice", "小艾", "short", "player"),
    ("alice", "小艾", "a" * 129, "player"),
    ("alice", "小艾", "password123", "superuser"),
])
def test_invalid_signup_fields_are_rejected(store, username, nickname, password, role):
    with pytest.raises(AppError):
        store.create_user(username, nickname, password, role)


def test_wrong_and_unknown_credentials_have_same_public_error(store):
    store.create_user("alice", "小艾", "password123")
    errors = []
    for username in ("alice", "unknown"):
        with pytest.raises(AppError) as error:
            store.authenticate(username, "incorrect_password")
        errors.append((error.value.code, error.value.message))
    assert errors[0] == errors[1]


def test_concurrent_duplicate_registration_allows_only_one_account(store):
    def register(number):
        try:
            return store.create_user("sameuser", f"选手{number}", "password123")
        except AppError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(register, range(4)))
    assert len([value for value in outcomes if value]) == 1


def test_builtin_bank_has_thirty_complete_questions_and_ten_per_category(store):
    questions = store.list_questions()
    assert len(questions) == 30
    assert len({question["id"] for question in questions}) == 30
    assert len(store.categories()) == 3
    for category in store.categories():
        selected = store.select_questions(category, 10)
        assert len(selected) == len({question["id"] for question in selected}) == 10
        assert all(question["category"] == category for question in selected)
    for question in questions:
        assert isinstance(question["id"], str)
        assert len(question["options"]) == 4
        assert 0 <= question["answer_index"] <= 3
        assert question["explanation"]
    with pytest.raises(AppError):
        store.select_questions(count=31)


def test_edit_is_versioned_and_snapshotted_match_keeps_original(store):
    users = make_users(store)
    original = store.list_questions()[0]
    store.create_match("match-1", "room-1", "auto", users[0]["id"], users, [original])
    payload = dict(original, prompt="修改后的新题目？", active=False)
    saved = store.save_question(payload, original["id"])
    assert saved["id"] == original["id"]
    assert saved["version"] == original["version"] + 1
    assert len(store.list_questions()) == 30
    assert original["id"] not in {q["id"] for q in store.list_questions(active_only=True)}
    assert store.match_detail("match-1")["questions"] == [original]


@pytest.mark.parametrize("patch", [
    {"options": ["甲", "乙"]}, {"answer_index": True}, {"answer_index": 4},
    {"prompt": " "}, {"active": "false"}, {"explanation": ""},
    {"options": ["甲", "甲", "丙", "丁"]},
])
def test_question_validation_rejects_invalid_fields(store, patch):
    payload = dict(store.list_questions()[0], **patch)
    with pytest.raises(AppError):
        store.save_question(payload)
    assert len(store.list_questions()) == 30


def test_completion_is_idempotent_and_history_is_private(store):
    users = make_users(store)
    outsider = store.create_user("other", "其他人", "password123")
    store.create_match("match-1", "room-1", "auto", users[0]["id"], users,
                       store.select_questions())
    result = completed_result(users)
    with ThreadPoolExecutor(max_workers=4) as pool:
        saved = list(pool.map(lambda _: store.finish_match("match-1", result), range(4)))
    assert saved.count(True) == 1
    assert saved.count(False) == 3
    history = store.history(users[0]["id"])
    assert history["summary"] == {"matches": 1, "wins": 1, "points": 20, "accuracy": 66.67}
    assert len(history["matches"]) == 1
    assert history["matches"][0]["match_id"] == "match-1"
    assert history["matches"][0]["score"] == 20
    assert store.history(outsider["id"]) == {
        "summary": {"matches": 0, "wins": 0, "points": 0, "accuracy": 0.0}, "matches": []}
    assert "password_hash" not in json.dumps(store.match_detail("match-1"))
    assert store.match_detail("missing") is None


def test_invalid_completion_rolls_back_without_any_partial_scores(store):
    users = make_users(store)
    store.create_match("match-1", "room-1", "auto", users[0]["id"], users,
                       store.select_questions())
    result = completed_result(users)
    result["players"][1]["user_id"] = "forged-user"
    with pytest.raises(AppError):
        store.finish_match("match-1", result)
    assert store.match_detail("match-1")["status"] == "RUNNING"
    assert store.history(users[0]["id"])["summary"]["matches"] == 0
    assert store.finish_match("match-1", completed_result(users)) is True


def test_constructor_preserves_running_matches_and_recovery_interrupts_explicitly(tmp_path):
    from quiz.store import Store

    path = tmp_path / "quiz.sqlite3"
    first = Store(path)
    users = make_users(first)
    first.create_match("match-1", "room-1", "auto", users[0]["id"], users,
                       first.select_questions())
    first.close()
    reopened = Store(path)
    try:
        assert reopened.match_detail("match-1")["status"] == "RUNNING"
        assert reopened.mark_interrupted() == 1
        assert reopened.mark_interrupted() == 0
        assert reopened.match_detail("match-1")["status"] == "INTERRUPTED"
        assert reopened.history(users[0]["id"])["matches"][0]["status"] == "INTERRUPTED"
        assert reopened.history(users[0]["id"])["summary"]["matches"] == 0
        assert reopened.finish_match("match-1", completed_result(users)) is False
    finally:
        reopened.close()


def test_interrupted_result_and_manual_host_never_add_long_term_statistics(store):
    users = make_users(store)
    host = store.create_user("hostuser", "主持人", "password123")
    store.create_match("match-1", "room-1", "manual", host["id"], users,
                       store.select_questions())
    result = completed_result(users)
    result.update(status="INTERRUPTED", reason="主持人离开")
    assert store.finish_match("match-1", result)
    assert store.history(users[0]["id"])["summary"]["matches"] == 0
    assert store.history(host["id"])["summary"]["matches"] == 0
    assert store.match_detail("match-1")["host_id"] == host["id"]
