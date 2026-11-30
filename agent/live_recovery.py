"""Record a guarded W3 recovery and investigate its saved outage snapshot.

Run after the SSM guard has finished. This worker never starts services or
creates telemetry; the broker and application are responsible for replay.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

from dotenv import load_dotenv

from agent import case_hunt, hunt, live_case, live_source, recover_agent
from agent.core import redact
from service.mongodb_store import collection, database

LOG = logging.getLogger("smiot.agent.live_recovery")
STATE = Path("/var/lib/smiot/recovery")
AI_URL = "https://api.shopaikey.com/v1/chat/completions"
MODEL = "gpt-5.6-terra"


def read_key(path: str) -> str | None:
    try:
        lines = [line.strip() for line in Path(path).read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    except (OSError, UnicodeError):
        return None
    for line in lines:
        name, sep, value = line.partition(":")
        if sep and name.strip().upper() == "API-KEY":
            return value.strip() or None
    return lines[0] if len(lines) == 1 and len(lines[0]) >= 20 and " " not in lines[0] else None


class SnapshotHost:
    """Read only the snapshot captured before the guarded restart."""

    def __init__(self, record: dict):
        self.record = record

    def unit(self) -> dict:
        return self.record.get("unit") or {}

    def logs(self) -> list[tuple[float, str]]:
        return [(float(t), live_source.scrub(line)) for t, line in self.record.get("log") or []]

    def diagnostics(self) -> dict:
        return self.record.get("diagnostics") or {}


def snapshot_for(guard_id: str, state_dir: Path = STATE) -> dict:
    name = hashlib.sha256(guard_id.encode()).hexdigest()[:24] + ".json"
    path = state_dir / "evidence" / name
    return json.loads(path.read_text(encoding="utf-8"))


def _health() -> dict:
    with urlopen("http://127.0.0.1:8080/healthz", timeout=5) as response:
        return {**json.loads(response.read().decode("utf-8")), "http_status": response.status}


def record_recovery(guard: dict, snapshot: dict, *, now=None) -> tuple[str, dict]:
    """Create one system incident and close it only with independent readback."""
    from service.incident_lifecycle import close_incident, open_incident

    now = now or datetime.now(timezone.utc)
    guard_id = str(guard["incident_id"])
    detected = datetime.fromtimestamp(float(snapshot["at"]), timezone.utc)
    existing = collection("agent_recovery_reports").find_one(
        {"guard_id": guard_id}, {"incident_id": 1, "agent_status": 1})
    if existing:
        incident_id = str(existing["incident_id"])
        if existing.get("agent_status") == "complete":
            return incident_id, {"status": "already_recorded"}
        incident = collection("operational_incidents").find_one(
            {"_id": incident_id}, {"recovery_verification": 1}) or {}
        return incident_id, incident.get("recovery_verification") or {"status": "resume_unverified"}
    incident_id = open_incident(
        "service_down", "_system", None, synthetic=True,
        opened_by="local_recovery", detected_at=detected,
        details={"guard_id": guard_id, "guard_cause": guard.get("cause"),
                 "guard_status": guard.get("status"), "guard_actions": guard.get("actions") or []},
    )
    stopped = [datetime.fromtimestamp(float(t), timezone.utc)
               for t, line in snapshot.get("log") or []
               if "Stopped smiot.service" in str(line) and 0 <= float(snapshot["at"]) - float(t) <= 900]
    if stopped:
        collection("operational_incidents").update_one(
            {"_id": incident_id}, {"$min": {"fault_started_at": max(stopped)}})
    safe_snapshot = redact(snapshot)
    safe_guard = redact(guard)
    collection("agent_recovery_reports").update_one(
        {"guard_id": guard_id},
        {"$setOnInsert": {"guard_id": guard_id, "incident_id": incident_id,
                          "created_at": now, "snapshot": safe_snapshot, "guard": safe_guard,
                          "agent_status": "pending"}}, upsert=True,
    )
    health = _health()
    row = collection("telemetry").find_one(
        {"timestamp": {"$gt": detected}, "source.demo_seed_version": {"$exists": False}},
        {"timestamp": 1, "source": 1}, sort=[("timestamp", -1)],
    )
    healthy = all(health.get(name) == "ok" for name in ("app", "mongo", "mqtt"))
    sample_at = row.get("timestamp") if row else None
    if sample_at is not None and sample_at.tzinfo is None:
        sample_at = sample_at.replace(tzinfo=timezone.utc)
    fresh = bool(sample_at and 0 <= (now - sample_at).total_seconds() <= 180)
    verification = {"guard_id": guard_id, "guard_status": guard.get("status"),
                    "healthz": health, "latest_telemetry_at": sample_at,
                    "http_status": health.get("http_status"),
                    "newest_sample_age_s": health.get("newest_sample_age_seconds"),
                    "checked_at": now, "verified_at": now,
                    "fresh_telemetry": fresh, "verified": bool(healthy and fresh)}
    if guard.get("status") == "recovered" and healthy and fresh:
        close_incident(incident_id, recovery_evidence=verification, closed_by="w3_guarded_recovery")
    else:
        collection("operational_incidents").update_one(
            {"_id": incident_id}, {"$set": {"status": "recovering", "recovery_check": verification}})
    return incident_id, verification


def investigate(guard_id: str, incident_id: str, snapshot: dict) -> dict:
    """AI labels the cause and searches evidence; all decisions remain code owned."""
    key = read_key(os.getenv("SMIOT_AI_KEY_FILE", "/etc/smiot/ai.key"))
    if not key:
        return {"status": "key_unavailable"}
    send = hunt.chat_sender(AI_URL, key, attempts=2)
    result: dict = {"status": "complete"}
    for attempt in range(2):
        try:
            result["diagnosis"] = recover_agent.diagnose(SnapshotHost(snapshot), send, MODEL)
            break
        except Exception as exc:
            LOG.warning("w3_ai_diagnosis_failed incident=%s attempt=%s error=%s",
                        incident_id, attempt + 1, type(exc).__name__)
            result["diagnosis_error"] = type(exc).__name__
            if attempt == 0:
                time.sleep(2)
    if result.get("diagnosis"):
        result.pop("diagnosis_error", None)
    try:
        get = live_source.datadog_getter(os.getenv("DD_API_KEY", ""), os.getenv("DD_APP_KEY", ""), timeout=10)
        case, report = live_case.build(database(), incident_id, get)
        result["impact"] = redact(case.get("impact"))
        items = [item["item"] for item in report.get("missing_evidence") or []
                 if item.get("item") in case_hunt.ITEMS]
        result["missing_evidence"] = items
        if items:
            steps: list = []
            found = case_hunt.hunt_case(case, items, send, MODEL, steps)
            result["search"] = redact({**found, "log": steps})
            if found.get("error"):
                result["search_error"] = str(found["error"])[:80]
            runs = Path(os.getenv("SMIOT_AI_RUNS_DIR", "/var/lib/smiot-agent/runs"))
            runs.mkdir(parents=True, exist_ok=True)
            path = runs / f"tim-{incident_id}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.json"
            path.write_text(json.dumps(result["search"], ensure_ascii=False, default=str), encoding="utf-8")
    except Exception as exc:
        LOG.warning("w3_ai_evidence_search_failed incident=%s error=%s", incident_id, type(exc).__name__)
        result["search_error"] = type(exc).__name__
    if "diagnosis_error" in result or "search_error" in result:
        result["status"] = "partial"
    return result


def run(result_file: Path) -> dict:
    load_dotenv("/etc/smiot/app.env")
    lines = result_file.read_text(encoding="utf-8", errors="replace").splitlines()
    guard = next(json.loads(line) for line in reversed(lines) if line.startswith('{"event":"smiot.guarded_recovery"'))
    if guard.get("status") != "recovered":
        return {"status": "guard_not_recovered", "guard_status": guard.get("status")}
    guard_id = str(guard["incident_id"])
    snapshot = snapshot_for(guard_id)
    incident_id, verification = record_recovery(guard, snapshot)
    if verification.get("status") == "already_recorded":
        return {"status": "already_recorded", "incident_id": incident_id}
    try:
        from agent.telemetry_reconcile import audit_recent
        audited = audit_recent()
        reconciliation = {"groups": len(audited),
                          "missing": sum(int(x.get("missing_count") or 0) for x in audited)}
    except Exception as exc:
        reconciliation = {"error": type(exc).__name__}
    ai = investigate(guard_id, incident_id, snapshot)
    collection("agent_recovery_reports").update_one(
        {"guard_id": guard_id}, {"$set": {"verification": verification,
                                          "reconciliation": reconciliation,
                                          "agent": ai, "agent_status": ai.get("status"),
                                          "completed_at": datetime.now(timezone.utc)}})
    return {"status": "recorded", "incident_id": incident_id,
            "verified": verification.get("fresh_telemetry"), "agent_status": ai.get("status"),
            "reconciliation": reconciliation}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--result-file", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.result_file), ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
