"""Real TCP matches through the core, with SQLite outcomes and no game mocks."""
import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from quiz.client import Client
from quiz.config import Config
from quiz.errors import AppError
from quiz.server import QuizServer
from quiz.store import Store


@pytest.fixture
async def match_rig():
    root = Path(__file__).resolve().parents[1] / "logs" / "tests" / ("matches-" + uuid4().hex)
    root.mkdir(parents=True)
    config = Config(port=0, database=root / "matches.sqlite3", log_dir=root,
                    question_seconds=5, answer_seconds=2, reveal_seconds=.04,
                    heartbeat_interval=.2, heartbeat_timeout=5, requests_per_second=500)
    server = QuizServer(config)
    await server.start()
    servers, clients = [server], []

    async def add(index, admin=False, target=None, existing=False):
        target = target or server
        username = f"matchuser{index}"
        if not existing:
            await asyncio.to_thread(target.store.create_user, username, f"比赛选手{index}",
                                    "test-pass-123", "admin" if admin else "player")
        client = Client("127.0.0.1", target.port)
        clients.append(client)
        await client.connect()
        await client.login(username, "test-pass-123")
        return client

    yield server, add, clients, servers, config
    for client in clients:
        await client.close()
    for running in reversed(servers):
        if not running.stopping:
            await running.stop()


async def start_match(host, players, mode):
    state = await host.request("CREATE_ROOM", {"name": "真实竞赛验证", "mode": mode})
    room_id = state["room"]["id"]
    for player in players:
        if player is not host:
            await player.request("JOIN_ROOM", {"room_id": room_id})
    if mode == "manual":
        state = await host.request("START")
    else:
        for player in players:
            state = await player.request("READY", {"ready": True})
    assert state["room"]["match"]["total_questions"] == 10
    return state["room"]["match"]


async def wait_match(client, predicate, timeout=5):
    async with asyncio.timeout(timeout):
        while True:
            state = await client.request("GET_STATE")
            match = state["room"]["match"]
            if predicate(match):
                return match
            await asyncio.sleep(.025)


async def finish_auto(player, snapshots):
    for index, question in enumerate(snapshots, 1):
        match = await wait_match(player, lambda m: m["round_index"] == index and m["phase"] == "BUZZ_OPEN")
        assert match["question"]["prompt"] == question["prompt"]
        assert match["question"]["options"] == question["options"]
        assert "answer_index" not in match["question"]
        assert "explanation" not in match["question"]
        assert match["last_result"] is None
        payload = {"round_id": match["round_id"]}
        await player.request("BUZZ", payload)
        answered = await player.request("ANSWER", {**payload, "answer_index": question["answer_index"]})
        assert answered["room"]["match"]["scores"][player.user["id"]] == index * 10
    return await wait_match(player, lambda m: m["status"] == "COMPLETED")


async def test_manual_wrong_answer_reopens_and_retries_never_duplicate_points(match_rig):
    server, add, *_ = match_rig
    host, first, second = await add(1), await add(2), await add(3)
    match = await start_match(host, [first, second], "manual")
    snapshots = (await asyncio.to_thread(server.store.match_detail, match["match_id"]))["questions"]
    assert host.user["id"] not in match["players"]
    payload = {"round_id": match["round_id"]}
    await first.request("BUZZ", payload)
    reopened = await first.request("ANSWER", {**payload, "answer_index": (snapshots[0]["answer_index"] + 1) % 4})
    reopened = reopened["room"]["match"]
    assert reopened["phase"] == "BUZZ_OPEN"
    assert first.user["id"] not in reopened["eligible"]
    assert second.user["id"] in reopened["eligible"]
    assert reopened["scores"] == {first.user["id"]: 0, second.user["id"]: 0}
    with pytest.raises(AppError) as error:
        await first.request("BUZZ", payload)
    assert error.value.code == "NOT_ELIGIBLE"
    await second.request("BUZZ", payload)
    answer = second.make_request("ANSWER", {**payload, "answer_index": snapshots[0]["answer_index"]})
    accepted = await second.send_request(answer)
    assert accepted["room"]["match"]["scores"][second.user["id"]] == 10
    assert await second.send_request(answer) == accepted
    with pytest.raises(AppError) as error:
        await second.request("ANSWER", answer["payload"])
    assert error.value.code == "INVALID_PHASE"

    for index in range(1, 10):
        next_state = await host.request("NEXT", {"round_id": f'{match["match_id"]}:{index}'})
        current = next_state["room"]["match"]
        payload = {"round_id": current["round_id"]}
        await second.request("BUZZ", payload)
        await second.request("ANSWER", {**payload, "answer_index": snapshots[index]["answer_index"]})
    completed = await host.request("NEXT", {"round_id": f'{match["match_id"]}:10'})
    assert completed["room"]["match"]["status"] == "COMPLETED"
    history = await second.request("HISTORY")
    assert history["summary"] == {"matches": 1, "wins": 1, "points": 100, "accuracy": 100.0}
    assert (await first.request("HISTORY"))["summary"] == {"matches": 1, "wins": 0, "points": 0, "accuracy": 0.0}
    assert (await host.request("HISTORY"))["summary"]["matches"] == 0
    detail = await second.request("MATCH_DETAIL", {"match_id": match["match_id"]})
    assert len(detail["result"]["rounds"][0]["attempts"]) == 2
    assert [attempt["outcome"] for attempt in detail["result"]["rounds"][0]["attempts"]] == ["wrong", "correct"]


async def test_auto_ten_questions_keep_starting_snapshot_after_admin_edit(match_rig):
    server, add, *_ = match_rig
    first, second, admin = await add(1), await add(2), await add(3, admin=True)
    match = await start_match(first, [first, second], "auto")
    original = await asyncio.to_thread(server.store.match_detail, match["match_id"])
    snapshots = original["questions"]
    target = snapshots[5]
    edited = await admin.request("ADMIN_SAVE_QUESTION", {
        **target, "question_id": target["id"], "prompt": "此题修改只应影响后续比赛？",
        "answer_index": (target["answer_index"] + 1) % 4, "active": False,
    })
    assert edited["version"] == target["version"] + 1
    assert edited["prompt"] != target["prompt"]
    completed = await finish_auto(first, snapshots)
    assert completed["scores"] == {first.user["id"]: 100, second.user["id"]: 0}
    expected = {"matches": 1, "wins": 1, "points": 100, "accuracy": 100.0}
    assert (await first.request("HISTORY"))["summary"] == expected
    assert (await first.request("HISTORY"))["summary"] == expected
    stored = await asyncio.to_thread(server.store.match_detail, match["match_id"])
    assert stored["questions"] == snapshots
    assert len(stored["result"]["rounds"]) == 10
    assert stored["result"]["rounds"][5]["question"] == target
    assert stored["result"]["rounds"][5]["question_version"] == target["version"]
    assert all(round_["status"] == "RESOLVED" for round_ in stored["result"]["rounds"])
    pages = [await first.request("MATCH_DETAIL", {"match_id": match["match_id"], "offset": offset, "limit": 3})
             for offset in (0, 3, 6, 9)]
    assert [round_["round_index"] for page in pages for round_ in page["result"]["rounds"]] == list(range(1, 11))


async def test_forged_roles_identities_and_match_details_do_not_bypass_permissions(match_rig):
    server, add, clients, *_ = match_rig
    host, first, second, outsider, admin = [await add(i, admin=i == 5) for i in range(1, 6)]
    applicant = Client("127.0.0.1", server.port)
    clients.append(applicant)
    await applicant.connect()
    registered = await applicant.request("REGISTER", {
        "username": "forged_admin", "nickname": "伪造管理员", "password": "test-pass-123", "role": "admin"})
    assert registered["user"]["role"] == "player"
    await applicant.login("forged_admin", "test-pass-123")
    with pytest.raises(AppError) as error:
        await applicant.request("ADMIN_QUESTIONS", {"role": "admin", "user_id": admin.user["id"]})
    assert error.value.code == "FORBIDDEN"

    state = await host.request("CREATE_ROOM", {"name": "权限验证", "mode": "manual"})
    for player in (first, second):
        await player.request("JOIN_ROOM", {"room_id": state["room"]["id"]})
    with pytest.raises(AppError) as error:
        await first.request("START", {"user_id": host.user["id"], "role": "admin"})
    assert error.value.code == "HOST_ONLY"
    match = (await host.request("START"))["room"]["match"]
    payload = {"round_id": match["round_id"]}
    await first.request("BUZZ", payload)
    with pytest.raises(AppError) as error:
        await second.request("ANSWER", {**payload, "user_id": first.user["id"], "answer_index": 0, "score": 999})
    assert error.value.code == "NOT_HOLDER"
    for reader in (host, first, admin):
        with pytest.raises(AppError) as error:
            await reader.request("MATCH_DETAIL", {"match_id": match["match_id"]})
        assert error.value.code == "MATCH_RUNNING"
    with pytest.raises(AppError) as error:
        await outsider.request("MATCH_DETAIL", {"match_id": match["match_id"], "user_id": first.user["id"], "role": "admin"})
    assert error.value.code == "FORBIDDEN"
    await host.request("LEAVE_ROOM")
    for reader in (host, first, admin):
        detail = await reader.request("MATCH_DETAIL", {"match_id": match["match_id"]})
        assert detail["status"] == "INTERRUPTED"
    with pytest.raises(AppError) as error:
        await outsider.request("MATCH_DETAIL", {"match_id": match["match_id"]})
    assert error.value.code == "FORBIDDEN"
    assert (await outsider.request("HISTORY", {"user_id": first.user["id"]}))["matches"] == []
    assert (await first.request("HISTORY"))["summary"]["points"] == 0


async def test_restart_recovers_unfinished_record_without_counting_it_in_history(match_rig):
    server, add, _, servers, config = match_rig
    first, second = await add(1), await add(2)
    match = await start_match(first, [first, second], "auto")
    snapshots = (await asyncio.to_thread(server.store.match_detail, match["match_id"]))["questions"]
    await finish_auto(first, snapshots)
    completed_summary = (await first.request("HISTORY"))["summary"]
    assert completed_summary == {"matches": 1, "wins": 1, "points": 100, "accuracy": 100.0}
    second_match = await start_match(first, [first, second], "auto")
    await server.stop()

    # Model a committed RUNNING database row left by an abrupt process exit.
    # This exercises actual startup recovery; it does not claim an OS kill test.
    store = await asyncio.to_thread(Store, config.database)
    try:
        await asyncio.to_thread(store.create_match, "unfinished-after-crash", "lost-room", "auto",
                                first.user["id"], [first.user, second.user], snapshots)
        assert (await asyncio.to_thread(store.match_detail, "unfinished-after-crash"))["status"] == "RUNNING"
        assert (await asyncio.to_thread(store.match_detail, second_match["match_id"]))["status"] == "INTERRUPTED"
    finally:
        await asyncio.to_thread(store.close)

    restarted = QuizServer(config)
    await restarted.start()
    servers.append(restarted)
    reconnected = await add(1, target=restarted, existing=True)
    history = await reconnected.request("HISTORY")
    assert history["summary"] == completed_summary
    statuses = {row["match_id"]: row["status"] for row in history["matches"]}
    assert statuses == {match["match_id"]: "COMPLETED", second_match["match_id"]: "INTERRUPTED",
                        "unfinished-after-crash": "INTERRUPTED"}
    recovered = await reconnected.request("MATCH_DETAIL", {"match_id": "unfinished-after-crash"})
    assert recovered["status"] == "INTERRUPTED"
    assert recovered["result"]["status"] == "INTERRUPTED"
    assert await asyncio.to_thread(restarted.store.mark_interrupted) == 0
