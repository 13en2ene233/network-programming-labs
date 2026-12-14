import json
import math
import time

from .common import AGENTS, OFFLINE_SECONDS, TARGETS, database, encode

DEFAULTS = {"interval": 5, "threshold": 2, "enabled": list(TARGETS), "paused": [], "window": 600, "slo": 99}
SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agents (id TEXT PRIMARY KEY, seen REAL NOT NULL,
    online INTEGER NOT NULL, queued INTEGER NOT NULL, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS results (id TEXT PRIMARY KEY, agent TEXT NOT NULL,
    target TEXT NOT NULL, observed REAL NOT NULL, received REAL NOT NULL, late INTEGER NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS results_window ON results(observed);
CREATE INDEX IF NOT EXISTS results_pair ON results(agent, target, observed DESC);
CREATE TABLE IF NOT EXISTS verdicts (agent TEXT NOT NULL, target TEXT NOT NULL,
    observed REAL NOT NULL, streak INTEGER NOT NULL, active INTEGER NOT NULL,
    diagnosis TEXT, evidence TEXT NOT NULL, PRIMARY KEY(agent, target));
CREATE TABLE IF NOT EXISTS paths (id TEXT PRIMARY KEY, agent TEXT NOT NULL,
    target TEXT NOT NULL, observed REAL NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS paths_pair ON paths(agent, target, observed DESC);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, at REAL NOT NULL,
    agent TEXT, target TEXT, evidence TEXT, details TEXT NOT NULL);
"""


def event(connection, kind, *, agent=None, target=None, evidence=None, now=None, **details):
    connection.execute(
        "INSERT INTO events(kind,at,agent,target,evidence,details) VALUES (?,?,?,?,?,?)",
        (kind, time.time() if now is None else now, agent, target, evidence, encode(details)),
    )


def settings(connection):
    return json.loads(connection.execute("SELECT body FROM settings WHERE id=1").fetchone()["body"])


def initialize(path):
    with database(path) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript(SCHEMA)
        connection.execute("INSERT OR IGNORE INTO settings VALUES (1,?)", (encode(DEFAULTS),))
        event(connection, "center_started")


def configure(path, updates):
    with database(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = settings(connection)
        changed = {key: value for key, value in updates.items() if previous[key] != value}
        if changed:
            if "enabled" in changed:
                for target in set(previous["enabled"]) - set(changed["enabled"]):
                    connection.execute("DELETE FROM verdicts WHERE target=?", (target,))
            previous.update(changed)
            connection.execute("UPDATE settings SET body=? WHERE id=1", (encode(previous),))
            if set(changed) != {"paused"}:
                event(connection, "settings_changed", **changed)
        return previous


def expire(path, now=None):
    now = time.time() if now is None else now
    with database(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        expired = connection.execute("SELECT id FROM agents WHERE online=1 AND seen<=?", (now - OFFLINE_SECONDS,))
        for row in expired.fetchall():
            connection.execute("UPDATE agents SET online=0 WHERE id=?", (row["id"],))
            event(connection, "agent_offline", agent=row["id"], now=now)


def heartbeat(path, agent, queued, label, now=None):
    now = time.time() if now is None else now
    with database(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute("SELECT * FROM agents WHERE id=?", (agent,)).fetchone()
        if previous is None:
            event(connection, "agent_connected", agent=agent, now=now, label=label)
        elif not previous["online"]:
            event(connection, "agent_recovered", agent=agent, now=now, queued=queued)
        connection.execute(
            "INSERT INTO agents VALUES (?,?,1,?,?) ON CONFLICT(id) DO UPDATE SET "
            "seen=excluded.seen,online=1,queued=excluded.queued,label=excluded.label", (agent, now, queued, label),
        )
        return settings(connection)


def save_result(path, agent, result, now=None):
    now = time.time() if now is None else now
    identifier = result["result_id"]
    target = result["target"]
    observed = result["observed_at"]
    with database(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT agent,body,late FROM results WHERE id=?", (identifier,)).fetchone()
        if row:
            if row["agent"] != agent or json.loads(row["body"]) != result:
                raise ValueError("result_id already belongs to a different record")
            return {"result_id": identifier, "duplicate": True, "late": bool(row["late"])}
        config = settings(connection)
        previous = connection.execute(
            "SELECT * FROM verdicts WHERE agent=? AND target=?", (agent, target),
        ).fetchone()
        max_gap = max(config["interval"] * 2, 8)
        late = now - observed > max_gap or bool(previous and observed <= previous["observed"])
        connection.execute(
            "INSERT INTO results VALUES (?,?,?,?,?,?,?)",
            (identifier, agent, target, observed, now, int(late), encode(result)),
        )
        if not late and target in config["enabled"]:
            advance(connection, agent, result, previous, config["threshold"], max_gap, now)
        return {"result_id": identifier, "duplicate": False, "late": late}


def advance(connection, agent, result, previous, threshold, max_gap, now):
    target, observed, identifier = (result[k] for k in ("target", "observed_at", "result_id"))
    layer = result["failed_layer"]
    diagnosis = f'{result["cause"]}/{layer}' if layer else None
    active = bool(previous and previous["active"])
    streak = 0
    if layer:
        same_series = previous and previous["diagnosis"] == diagnosis and observed - previous["observed"] <= max_gap
        streak = (previous["streak"] if same_series else 0) + 1
        if not active and streak >= threshold:
            active = True
            event(connection, "alert_opened", agent=agent, target=target, evidence=identifier,
                  now=now, diagnosis=diagnosis, streak=streak, threshold=threshold)
        elif active and previous["diagnosis"] != diagnosis:
            event(connection, "diagnosis_changed", agent=agent, target=target, evidence=identifier,
                  now=now, diagnosis=diagnosis)
    elif active:
        active = False
        event(connection, "target_recovered", agent=agent, target=target, evidence=identifier,
              now=now, previous=previous["diagnosis"])
    connection.execute(
        "INSERT INTO verdicts VALUES (?,?,?,?,?,?,?) ON CONFLICT(agent,target) DO UPDATE SET "
        "observed=excluded.observed,streak=excluded.streak,active=excluded.active,"
        "diagnosis=excluded.diagnosis,evidence=excluded.evidence",
        (agent, target, observed, streak, int(active), diagnosis, identifier),
    )


def path_signature(path):
    if path["exit_code"] != 0 or not path["hops"]:
        return None
    groups = {}
    for hop in path["hops"]:
        groups.setdefault(hop["hop"], set()).update(hop["addresses"])
    normalized = [(hop, sorted(addresses)) for hop, addresses in sorted(groups.items())]
    return normalized if any(path["ip"] in addresses for _, addresses in normalized) else None


def save_path(path, agent, body):
    with database(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        previous = connection.execute(
            "SELECT body FROM paths WHERE agent=? AND target=? AND observed<? ORDER BY observed DESC LIMIT 1",
            (agent, body["target"], body["observed_at"]),
        ).fetchone()
        changed = False
        if previous:
            before, after = path_signature(json.loads(previous["body"])), path_signature(body)
            changed = bool(before and after and before != after)
        cursor = connection.execute("INSERT OR IGNORE INTO paths VALUES (?,?,?,?,?)",
                                    (body["result_id"], agent, body["target"], body["observed_at"], encode(body)))
        if cursor.rowcount and changed:
            event(connection, "path_changed", agent=agent, target=body["target"], evidence=body["result_id"])
        return {"result_id": body["result_id"], "duplicate": cursor.rowcount == 0}


def record(row):
    return {**json.loads(row["body"]), "agent": row["agent"], "received_at": row["received"], "late": bool(row["late"])}


def metrics(records, expected, slo):
    valid = sorted(r["total_ms"] for r in records if not r["failed_layer"])
    total, good = len(records), len(valid)
    budget = math.floor(total * (100 - slo) / 100)
    result = {f"p{p}": valid[math.ceil(good * p / 100) - 1] if good else None for p in (50, 95, 99)}
    return {**result, "total": total, "good": good, "failures": total - good, "expected": expected,
            "missing": max(0, expected - total), "availability": round(100 * good / total, 3) if total else None,
            "budget": budget, "remaining": budget - (total - good)}


def consensus(rows, agents, config, now):
    """Only independently measured, comparable live results qualify as agreement."""
    if rows[0]["target"] not in config["enabled"]:
        return {"state": "disabled", "agents": []}
    fresh = []
    for row in rows:
        verdict = row["verdict"]
        if (agents.get(row["agent"], {}).get("online") and verdict
                and now - verdict["observed"] <= max(8, config["interval"] * 2)):
            fresh.append(row)
    result = {"agents": [row["agent"] for row in fresh],
              "evidence": [row["verdict"]["evidence"] for row in fresh]}
    if len(fresh) < 2:
        return {**result, "state": "single" if fresh else "unknown"}
    left, right = (row["verdict"] for row in fresh)
    if abs(left["observed"] - right["observed"]) > config["interval"] + 2:
        return {**result, "state": "unaligned"}
    if left["diagnosis"] != right["diagnosis"]:
        return {**result, "state": "disagree"}
    if not left["diagnosis"]:
        return {**result, "state": "healthy"}
    return {**result, "state": "confirmed" if left["active"] and right["active"] else "pending",
            "diagnosis": left["diagnosis"]}


def dashboard(path, now=None):
    now = time.time() if now is None else now
    with database(path) as connection:
        connection.execute("BEGIN")
        config = settings(connection)
        cutoff = now - config["window"]
        agents = {r["id"]: dict(r) for r in connection.execute("SELECT * FROM agents")}
        pairs = []
        for agent in AGENTS:
            for target in TARGETS:
                recent = [record(row) for row in connection.execute(
                    "SELECT * FROM results WHERE agent=? AND target=? AND observed>=? ORDER BY observed DESC",
                    (agent, target, cutoff),
                )]
                verdict = connection.execute("SELECT * FROM verdicts WHERE agent=? AND target=?", (agent, target)).fetchone()
                first = connection.execute(
                    "SELECT observed FROM results WHERE agent=? AND target=? ORDER BY observed LIMIT 1", (agent, target),
                ).fetchone()
                expected = 0
                if first:
                    expected = max(0, math.floor((now - first["observed"]) / config["interval"]) + 1)
                    expected = min(expected, math.ceil(config["window"] / config["interval"]))
                route = connection.execute(
                    "SELECT body FROM paths WHERE agent=? AND target=? ORDER BY observed DESC LIMIT 1", (agent, target),
                ).fetchone()
                trend = [{key: item[key] for key in ("result_id", "observed_at", "total_ms", "failed_layer", "late")}
                         for item in reversed(recent)]
                pairs.append({"agent": agent, "target": target, "verdict": dict(verdict) if verdict else None, "trend": trend,
                              "metrics": metrics(recent, expected, config["slo"]),
                              "latest": recent[0] if recent else None, "history": list(reversed(recent[:40])),
                              "path": json.loads(route["body"]) if route else None})
        events = [{**dict(row), "details": json.loads(row["details"])} for row in connection.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT 100",
        )]
        agreement = {key: consensus([p for p in pairs if p["target"] == key], agents, config, now)
                     for key in TARGETS}
        return {"now": now, "settings": config, "agents": agents, "targets": list(TARGETS.values()), "consensus": agreement,
                "pairs": pairs, "events": events, "offline_after": OFFLINE_SECONDS}


def evidence(path, identifier):
    with database(path) as connection:
        row = connection.execute("SELECT * FROM results WHERE id=?", (identifier,)).fetchone()
        if row:
            return record(row)
        route = connection.execute("SELECT * FROM paths WHERE id=?", (identifier,)).fetchone()
        return {**json.loads(route["body"]), "agent": route["agent"]} if route else None
