from uuid import uuid4

import pytest

from p6 import store


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "center.sqlite3"
    store.initialize(path)
    return path


def sample(at, failed=None, cause="target", **extra):
    return {"result_id": str(uuid4()), "observed_at": at, "target": "portal",
            "failed_layer": failed, "cause": cause if failed else None, "total_ms": 25.0, **extra}


def get_events(db, kind):
    return [row for row in store.dashboard(db, now=120)["events"] if row["kind"] == kind]


def test_threshold_suppression_recovery_and_restart(db):
    store.configure(db, {"threshold": 3, "interval": 2})
    for timestamp in (100, 102):
        store.save_result(db, "A", sample(timestamp, "tls"), now=timestamp)
    assert not get_events(db, "alert_opened")
    third = sample(104, "tls")
    store.save_result(db, "A", third, now=104)
    store.initialize(db)
    store.save_result(db, "A", sample(106, "tls"), now=106)
    opened = get_events(db, "alert_opened")
    assert len(opened) == 1 and opened[0]["evidence"] == third["result_id"]
    recovery = sample(108)
    store.save_result(db, "A", recovery, now=108)
    assert get_events(db, "target_recovered")[0]["evidence"] == recovery["result_id"]
    assert store.dashboard(db, now=108)["settings"]["threshold"] == 3


def test_ack_retry_and_collision(db):
    probe = sample(100, "http")
    assert not store.save_result(db, "A", probe, now=101)["duplicate"]
    assert store.save_result(db, "A", probe, now=102)["duplicate"]
    for agent, body in (("B", probe), ("A", {**probe, "failed_layer": "tls"})):
        with pytest.raises(ValueError):
            store.save_result(db, agent, body, now=103)
    snapshot = store.dashboard(db, now=105)
    assert snapshot["pairs"][0]["metrics"]["total"] == 1
    assert snapshot["pairs"][0]["verdict"]["streak"] == 1


def test_backfill_and_out_of_order_do_not_change_live_state(db):
    store.save_result(db, "A", sample(100), now=100)
    old_failure = sample(90, "http")
    assert store.save_result(db, "A", old_failure, now=101)["late"]
    assert store.save_result(db, "A", sample(99, "tls"), now=101)["late"]
    assert store.evidence(db, old_failure["result_id"])["late"]
    assert store.dashboard(db, now=101)["pairs"][0]["verdict"]["observed"] == 100
    assert not get_events(db, "alert_opened")


def test_agent_offline_has_separate_lifecycle(db):
    store.heartbeat(db, "B", 0, "node4", now=100)
    store.expire(db, now=106)
    assert store.dashboard(db, now=106)["agents"]["B"]["online"]
    store.expire(db, now=107)
    store.expire(db, now=110)
    assert not store.dashboard(db, now=110)["agents"]["B"]["online"]
    assert len(get_events(db, "agent_offline")) == 1
    assert not get_events(db, "alert_opened")
    store.heartbeat(db, "B", 5, "node4", now=111)
    assert get_events(db, "agent_recovered")[0]["details"]["queued"] == 5


def test_single_target_and_shared_resolver_are_distinct(db):
    for at, cause in ((100, "target"), (102, "dns_dependency"), (104, "dns_dependency")):
        store.save_result(db, "A", sample(at, "dns", cause), now=at)
    assert get_events(db, "alert_opened")[0]["details"]["diagnosis"] == "dns_dependency/dns"


def test_percentiles_budget_and_no_measurements():
    data = [{"total_ms": index, "failed_layer": None} for index in range(1, 100)]
    data += [{"failed_layer": "http", "total_ms": 5000}]
    summary = store.metrics(data, 102, 99)
    assert (summary["p50"], summary["p95"], summary["p99"]) == (50, 95, 99)
    assert summary["availability"] == 99 and summary["missing"] == 2 and summary["remaining"] == 0
    assert store.metrics([], 8, 99)["availability"] is None
    assert store.metrics(data + [data[-1]], 102, 99)["remaining"] == -1


def test_consensus_requires_fresh_comparable_points(db):
    for agent in ("A", "B"):
        store.heartbeat(db, agent, 0, "lab", now=100)
        store.save_result(db, agent, sample(100), now=100)
    assert store.dashboard(db, now=101)["consensus"]["portal"]["state"] == "healthy"
    store.save_result(db, "A", sample(102, "tls"), now=102)
    assert store.dashboard(db, now=102)["consensus"]["portal"]["state"] == "disagree"
    store.save_result(db, "B", sample(102, "tls"), now=102)
    assert store.dashboard(db, now=102)["consensus"]["portal"]["state"] == "pending"
    for agent in ("A", "B"):
        store.save_result(db, agent, sample(104, "tls"), now=104)
    confirmed = store.dashboard(db, now=104)["consensus"]["portal"]
    assert confirmed["state"] == "confirmed" and confirmed["diagnosis"] == "target/tls"
    assert len(confirmed["evidence"]) == 2
    store.heartbeat(db, "A", 0, "lab", now=108)
    store.expire(db, now=108)
    assert store.dashboard(db, now=108)["consensus"]["portal"]["state"] == "single"
    assert store.dashboard(db, now=115)["consensus"]["portal"]["state"] == "unknown"


def test_disabled_targets_reset_the_failure_streak(db):
    store.save_result(db, "A", sample(100, "http"), now=100)
    store.configure(db, {"enabled": ["api"]})
    assert store.dashboard(db, now=101)["consensus"]["portal"]["state"] == "disabled"
    store.configure(db, {"enabled": ["api", "portal"]})
    store.save_result(db, "A", sample(102, "http"), now=102)
    assert not get_events(db, "alert_opened")


def test_plot_preserves_time_and_window_boundaries(db):
    for index in range(123):
        at = 5 * index
        store.save_result(db, "A", sample(at), now=at)
    row = store.dashboard(db, now=611)["pairs"][0]
    assert row["metrics"]["missing"] == 0
    assert len(row["trend"]) == row["metrics"]["total"] == 120
    assert len(row["history"]) == 40
    assert row["trend"][0]["observed_at"] == 15


def test_vm_clock_skew_preserves_evidence(monkeypatch):
    from p6.agent import Agent

    agent = Agent.__new__(Agent)
    agent.clock_anchor = (400000, 200)
    monkeypatch.setattr("p6.agent.time.monotonic", lambda: 217)
    monkeypatch.setattr("p6.agent.time.time", lambda: 100017)
    assert agent.sample_time() == (100017, 400017)
