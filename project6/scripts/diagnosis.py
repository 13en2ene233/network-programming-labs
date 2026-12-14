"""Verify and rebuild the offline teaching replay from the archived node4 run."""
import json
import math
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "evidence" / "vm"
LAYERS = ["dns", "tcp", "tls", "http"]


def lines(name):
    return [json.loads(line) for line in (SOURCE / f"{name}.jsonl").read_text("utf-8").splitlines()]


def collect():
    data = json.loads((SOURCE / "dashboard.json").read_text("utf-8"))
    logs = {x["result_id"]: x for a in "AB" for x in lines("agent-" + a) if x["event"] == "probe"}
    receipts = {x["result_id"]: x for x in lines("center")
                if x["event"] == "result_received" and not x["duplicate"]}
    samples = {}
    for row in data["pairs"]:
        for r in row["history"]:
            rid = r["result_id"]
            assert rid not in samples
            raw, receipt = logs[rid], receipts[rid]
            for key in ("agent", "target", "config", "observed_at", "stages", "status_code",
                        "failed_layer", "cause", "dns_reference", "total_ms", "certificate"):
                assert raw.get(key) == r.get(key), (rid, key)
            # Reconstruct the stopping point without using the lab's fault setting.
            failed = next((key for key in LAYERS if raw["stages"][key]["state"] == "failed"), None)
            assert failed == r["failed_layer"], rid
            assert (receipt["agent"], receipt["target"], receipt["layer"], receipt["late"]) == (
                r["agent"], r["target"], failed, r["late"])
            states = [r["stages"][key]["state"] for key in LAYERS]
            n = LAYERS.index(failed) if failed else 4
            assert states == ["ok"] * n + (["failed"] + ["skipped"] * (3-n) if failed else [])
            assert all(("ms" in r["stages"][key]) == (states[i] != "skipped")
                       for i, key in enumerate(LAYERS))
            if n < 3:
                assert r["status_code"] is None
            if not failed:
                assert 200 <= r["status_code"] < 300
            samples[rid] = [raw, receipt, r["received_at"]]

    events = sorted(data["events"], key=lambda e: e["id"])
    for e in events:
        if e["kind"] not in ("alert_opened", "target_recovered"):
            continue
        r = logs[e["evidence"]]
        assert (r["agent"], r["target"]) == (e["agent"], e["target"])
        if e["kind"] == "alert_opened":
            info = e["details"]
            assert info["diagnosis"] == f'{r["cause"]}/{r["failed_layer"]}'
            assert info["streak"] == info["threshold"]
        else:
            assert not r["failed_layer"] and r["status_code"] == 200
    frames = []
    for step in lines("steps"):
        snap = step["dashboard"]
        pairs = []
        for row in snap["pairs"]:
            m = row["metrics"]
            ids = [r["result_id"] for r in row["history"]]
            values = sorted(logs[k]["total_ms"] for k in ids if not logs[k]["failed_layer"])
            assert m["total"] == len(ids) and m["good"] == len(values)
            for p in (50, 95, 99):
                assert m[f"p{p}"] == values[math.ceil(len(values)*p/100)-1]
            assert m["availability"] == round(100*len(values)/len(ids), 3)
            assert m["remaining"] == math.floor(len(ids)*(100-snap["settings"]["slo"])/100) - (len(ids)-len(values))
            pairs.append(dict(id=row["latest"]["result_id"], samples=ids, metrics=m,
                              active=row["verdict"]["active"]))
        frames.append(dict(name=step["name"], at=step["at"], agents=snap["agents"], pairs=pairs,
                           threshold=snap["settings"]["threshold"], event=snap["events"][0]["id"]))
    # Check the archived exercise before applying its explanatory captions.
    for i, target, layer in [(2, "portal", "dns"), (3, "portal", "tcp"), (4, "portal", "tls"),
                             (5, "api", "http"), (6, "portal", "dns"), (6, "api", "dns"),
                             (8, "api", "http"), (9, "portal", "tls"), (9, "api", "http"),
                             (12, "portal", None), (12, "api", "http"), (13, "api", None)]:
        rows = [logs[p["id"]] for p in frames[i]["pairs"] if logs[p["id"]]["target"] == target]
        assert {x["agent"] for x in rows} == {"A", "B"}
        assert all(r["failed_layer"] == layer for r in rows)
        if layer == "http":
            assert all(r["status_code"] == 503 for r in rows)
        if layer == "dns":
            assert all(r["dns_reference"] == ("ok" if i == 2 else "failed") for r in rows)
    assert frames[10]["agents"]["A"]["online"] and not frames[10]["agents"]["B"]["online"]
    assert frames[11]["agents"]["B"]["online"]
    start = next(e["at"] for e in events if e["id"] == 51)
    for p in frames[13]["pairs"]:
        seq = [logs[k] for k in p["samples"] if logs[k]["observed_at"] >= start]
        layer, count = ("tls", 8) if seq[0]["target"] == "portal" else ("http", 9)
        assert [r["failed_layer"] for r in seq] == [layer]*count + [None]*(10-count)
        assert len([e for e in events if e["kind"] == "alert_opened" and e["at"] >= start
                    and e["evidence"] == seq[1]["result_id"]]) == 1
        assert any(e["kind"] == "target_recovered" and e["evidence"] == seq[count]["result_id"]
                   for e in events)
    print(Counter(raw["failed_layer"] or "ok" for raw, _, _ in samples.values()))
    return dict(samples=samples, events=events, frames=frames)


def main():
    archive = collect()
    source = (ROOT / "scripts" / "diagnosis.html.in").read_text("utf-8")
    blob = json.dumps(archive, separators=(",", ":"), ensure_ascii=False).replace("<", r"\u003c")
    (ROOT / "p6" / "web" / "diagnosis.html").write_text(source.replace("__ARCHIVE__", blob), "utf-8")
    print("Verified", len(archive["samples"]), "probes,", len(archive["events"]), "events,",
          len(archive["frames"]), "snapshots")


if __name__ == "__main__":
    main()
