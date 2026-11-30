"""Independent host supervisor. No web server or remote monitoring dependency.

All changes to app state go through the existing guarded recovery executable.
Incidents are first journalled on disk so a MongoDB outage cannot erase detection.
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

LOG = logging.getLogger("smiot.local_supervisor")
ROOT = Path(__file__).resolve().parents[1]


def utc(value=None):
    return datetime.fromtimestamp(time.time() if value is None else value, timezone.utc)


@dataclass
class Settings:
    state_dir: Path = Path("/var/lib/smiot/supervisor")
    health_url: str = "http://127.0.0.1:8080/healthz"
    interval: float = 15
    failures_required: int = 2
    cooldown: float = 300
    fresh_seconds: float = 180
    auto_recover: bool = False


class Journal:
    """Atomic state and append-only outbox; events survive process/DB outages."""

    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True, mode=0o750)
        self.path = directory / "state.json"
        self.outbox = directory / "outbox"
        self.outbox.mkdir(exist_ok=True, mode=0o750)
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {"checks": {}}
        self._sequence = max([int(p.name.split("-")[0]) for p in self.outbox.glob("*.json")] + [0])

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.state, default=str), encoding="utf-8")
        temporary.replace(self.path)

    def event(self, event):
        event = {"_id": uuid.uuid4().hex, **event}
        self._sequence = max(time.time_ns(), self._sequence + 1)
        path = self.outbox / (f"{self._sequence:020d}-" + event["_id"] + ".json")
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(event, default=str, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
        return event

    def flush(self, store):
        # Bounded per pass; never discard a failed event.
        for path in sorted(self.outbox.glob("*.json"))[:200]:
            event = json.loads(path.read_text(encoding="utf-8"))
            store.event(event)
            path.unlink()


class MongoStore:
    def __init__(self, db):
        self.db = db

    def event(self, event):
        event = dict(event)
        event["created_at"] = datetime.fromisoformat(event["created_at"])
        event["timestamp"] = event["created_at"]
        link = self.db.supervisor_incident_links.find_one({"_id": event.get("incident_id")})
        if link:
            event["supervisor_incident_id"] = event["incident_id"]
            event["incident_id"] = str(link["incident_id"])
        self.db.local_monitor_events.update_one({"_id": event["_id"]}, {"$setOnInsert": event}, upsert=True)
        incident_id = event.get("incident_id")
        if not incident_id:
            return
        if event["event"] == "detected":
            document = {"incident_id": incident_id, "kind": event["kind"], "status": "open",
                        "farm_key": event["observation"].get("farm_key", "_system"),
                        "node_id": event["observation"].get("node_id"), "source": "local_supervisor",
                        "opened_by": "local_supervisor", "opened_at": event["created_at"],
                        "detected_at": event["created_at"],
                        "synthetic": bool(event["observation"].get("synthetic", False)),
                        "details": {"check": event["check"], "observation": event["observation"]},
                        "evidence": {"log_events": [], "action_command_ids": []}}
            # Existing device detectors may have opened this exact scope first.
            # Keep one canonical incident rather than fight its partial unique index.
            active = self.db.operational_incidents.find_one({"kind": document["kind"],
                "farm_key": document["farm_key"], "node_id": document["node_id"],
                "status": {"$in": ["open", "holding", "recovering"]}})
            if active and str(active["_id"]) != incident_id:
                self.db.local_monitor_events.update_one({"_id": event["_id"]}, {"$set": {
                    "incident_id": str(active["_id"]), "supervisor_incident_id": incident_id}})
                self.db.supervisor_incident_links.update_one({"_id": incident_id}, {"$set": {
                    "incident_id": str(active["_id"]) }}, upsert=True)
                incident_id = str(active["_id"])
            else:
                self.db.operational_incidents.update_one({"_id": incident_id}, {"$setOnInsert": document}, upsert=True)
            self.db.notifications.update_one({"_id": "local:" + incident_id}, {"$setOnInsert": {
                "message": "Bộ giám sát phát hiện: " + event["check"], "incident_id": incident_id,
                "category": "system", "severity": "warning", "read": False,
                "created_at": event["created_at"], "source": "local_supervisor"}}, upsert=True)
        elif event["event"] == "recovered":
            link = self.db.supervisor_incident_links.find_one({"_id": incident_id})
            incident_id = str(link["incident_id"]) if link else incident_id
            verification = event["verification"]
            if verification.get("verified") is True:
                self.db.operational_incidents.update_one({"_id": incident_id}, {"$set": {
                    "status": "recovered", "recovered_at": event["created_at"],
                    "updated_at": event["created_at"], "recovery_verification": verification}})
        elif event["event"] == "action_requested":
            self.db.action_ledger.update_one({"_id": incident_id + ":APP_START"}, {"$setOnInsert": {
                "incident_id": incident_id, "command_id": incident_id + ":APP_START", "farm_key": "_system",
                "node_id": None, "action": "APP_START", "state": "requested", "synthetic": False,
                "created_at": event["created_at"], "updated_at": event["created_at"],
                "requested_at": event["created_at"], "source": "local_supervisor"}}, upsert=True)
        elif event["event"] == "action_result":
            link = self.db.supervisor_incident_links.find_one({"_id": incident_id})
            incident_id = str(link["incident_id"]) if link else incident_id
            result = event["result"]
            self.db.operational_incidents.update_one({"_id": incident_id}, {"$set": {
                "local_recovery": result, "updated_at": event["created_at"],
                "diagnostics": result.get("diagnostics") or {},
                "last_action": "APP_START" if "start" in result.get("actions", []) else "REFUSED_GUARD"}})
            self.db.operational_decisions.update_one({"_id": incident_id + ":guard-decision"}, {"$setOnInsert": {
                "incident_id": incident_id, "farm_key": "_system", "node_id": None,
                "decision_type": "guarded_app_recovery", "proposed_action": "APP_START",
                "applied_action": "APP_START" if "start" in result.get("actions", []) else "REFUSED_GUARD",
                "reason": result.get("detail"), "cause": result.get("cause"),
                "source": "local_supervisor", "synthetic": False, "created_at": event["created_at"]}}, upsert=True)
            self.db.local_incident_logs.update_one({"_id": event["_id"]}, {"$setOnInsert": {
                "incident_id": incident_id, "timestamp": event["created_at"], "source": "guarded_recovery",
                "message": "Guard result: " + str(result.get("status")) + " / " + str(result.get("detail")),
                "status": result.get("status"), "cause": result.get("cause")}}, upsert=True)
            fields = {"status": result.get("status"), "result": result, "updated_at": event["created_at"],
                      "verified": result.get("status") == "recovered",
                      "state": "verified" if result.get("status") == "recovered" else "failed"}
            if result.get("status") == "recovered":
                fields.update(acknowledged_at=event["created_at"], verified_at=event["created_at"],
                              ack_kind="systemd_process_readback")
            else:
                fields["failed_at"] = event["created_at"]
            self.db.action_ledger.update_one({"_id": incident_id + ":APP_START"}, {"$set": fields})
            if result.get("status") == "recovered":
                self.db.agent_recovery_reports.update_one({"guard_id": result["incident_id"]}, {"$setOnInsert": {
                    "guard_id": result["incident_id"], "incident_id": incident_id, "guard": result,
                    "created_at": event["created_at"], "agent_status": "pending", "source": "local_supervisor"}}, upsert=True)

    def heartbeat(self, state, now):
        self.db.supervisor_state.update_one({"_id": "local"}, {"$set": {
            "checked_at": utc(now), "status": "running", "checks": state["checks"],
            "source": "local_supervisor"}}, upsert=True)


class Probes:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings
        self.started_at = utc()

    def __call__(self):
        result = {}
        try:
            done = subprocess.run(["systemctl", "show", "smiot.service", "--property=ActiveState", "--value"],
                                  capture_output=True, text=True, timeout=5, check=False)
            unit = done.stdout.strip() if done.returncode == 0 else "unknown"
        except (OSError, subprocess.TimeoutExpired):
            unit = "unknown"
        try:
            with urlopen(self.settings.health_url, timeout=4) as response:
                health = json.loads(response.read(65536))
                health["http_status"] = response.status
                app_ok = response.status == 200 and health.get("app") == "ok"
        except Exception as exc:
            health, app_ok = {"error": type(exc).__name__}, False
        result["app"] = {"ok": app_ok, "unit": unit, "health": health, "kind": "service_down"}
        try:
            self.db.command("ping")
            result["mongodb"] = {"ok": True, "kind": "dependency_degraded"}
            row = self.db.telemetry.find_one({"source.demo_seed_version": {"$exists": False}},
                                             {"timestamp": 1}, sort=[("timestamp", -1)])
            stamp = row.get("timestamp") if row else None
            if stamp and stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = (utc() - stamp).total_seconds() if stamp else None
            result["telemetry"] = {"ok": age is not None and 0 <= age <= self.settings.fresh_seconds,
                                   "latest_at": stamp.isoformat() if stamp else None,
                                   "age_seconds": age, "kind": "dependency_degraded"}
        except Exception as exc:
            result["mongodb"] = {"ok": False, "error": type(exc).__name__, "kind": "dependency_degraded"}
            result["telemetry"] = {"ok": None, "reason": "mongodb_unavailable", "kind": "dependency_degraded"}
        try:
            with socket.create_connection((os.getenv("MQTT_HOST", "127.0.0.1"), int(os.getenv("MQTT_PORT", "1883"))), 3):
                result["mqtt"] = {"ok": True, "kind": "dependency_degraded", "probe": "tcp_only"}
        except OSError as exc:
            result["mqtt"] = {"ok": False, "error": type(exc).__name__, "kind": "dependency_degraded"}
        if result["mongodb"]["ok"]:
            try:
                result.update(metric_observations(self.db, utc()))
                result.update(detector_observations(self.db, utc(), self.started_at))
            except Exception as exc:
                LOG.warning("device_monitor_query_failed error=%s", type(exc).__name__)
        return result


# Reuse the existing detector signals. Event counters open a case but cannot
# prove recovery; only the device/ACK/sample verifier can close these cases.
METRIC_RULES = {
    "smiot.virtual_plc.safety_trip": ("plc_safety_trip", "count", 0),
    "smiot.telemetry.sensor_flatline": ("soil_humidity_flatline", "gauge", 0),
    "smiot.telemetry.status_mismatch": ("false_offline", "gauge", 0),
    "smiot.crop.soil_moisture.review_required": ("soil_humidity_spike", "gauge", 0),
    "smiot.crop.vpd_ec.review_required": ("soil_humidity_out_of_range", "gauge", 0),
    "smiot.actuator.command_unacknowledged": ("actuator_command_unacknowledged", "count", 0),
    "smiot.ai.provider_failure": ("ai_provider_failure", "count", 0),
}


def detector_observations(db, now, started_at, *, stale_seconds=180, farms=None):
    """Missing heartbeats are failures too, independently of emitter liveness.

    A bounded startup grace permits the worker to evaluate its first samples.
    A heartbeat value of one from yesterday never proves current health.
    """
    from service.farm_registry import FARM_KEYS
    expected = FARM_KEYS if farms is None else farms
    results = {}
    grace = (now - started_at).total_seconds() < stale_seconds
    for farm in expected:
        row = db.local_metric_samples.find_one({"metric": "smiot.detector.evaluation_heartbeat",
            "tags.farm": farm, "type": "gauge"}, {"timestamp": 1, "value": 1}, sort=[("timestamp", -1)])
        stamp = (row or {}).get("timestamp")
        if stamp and stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        age = (now - stamp).total_seconds() if stamp else None
        healthy = age is not None and 0 <= age <= stale_seconds and row.get("value", 0) >= 1
        results[f"detector|{farm}"] = {"ok": True if healthy else None if grace else False,
            "kind": "detector_heartbeat_missing", "farm_key": farm, "node_id": None,
            "heartbeat_age_seconds": age, "startup_grace": grace, "synthetic": True,
            "verification_owner": "device_detector", "metric": "smiot.detector.evaluation_heartbeat"}
    return results


def metric_observations(db, now):
    from datetime import timedelta
    rows = db.local_metric_samples.aggregate([
        {"$match": {"metric": {"$in": list(METRIC_RULES)}, "timestamp": {"$gte": now - timedelta(seconds=180)}}},
        {"$sort": {"timestamp": -1}},
        {"$group": {"_id": {"metric": "$metric", "farm": "$tags.farm", "node": "$tags.node"},
                    "row": {"$first": "$$ROOT"}}}, {"$limit": 300},
    ], maxTimeMS=3000)
    observations = {}
    for group in rows:
        row = group["row"]
        kind, metric_type, normal = METRIC_RULES[row["metric"]]
        if row.get("type") != metric_type:
            continue
        tags, value = row.get("tags") or {}, row.get("value")
        farm = str(tags.get("farm") or "_system")
        raw_node = str(tags.get("node") or "").replace("node", "")
        node = int(raw_node) if raw_node.isdigit() else None
        incident = db.operational_incidents.find_one({"kind": kind, "farm_key": farm,
            "status": {"$in": ["open", "holding", "recovering"]}}, {"_id": 1})
        # Existing specialized handlers already own those incidents and their
        # verification lifecycle. New metrics only fill missing detections.
        if incident:
            continue
        key = f"{row['metric']}|{farm}|{node}"
        failed = value < normal if normal == 1 else value > normal
        observations[key] = {"ok": not failed, "kind": kind, "metric": row["metric"],
                             "value": value, "farm_key": farm, "node_id": node,
                             "verification_owner": "device_detector", "synthetic": True}
    return observations


def guarded_recover(incident_id):
    """Load the audited guard; never execute model text or restart a healthy app."""
    path = ROOT / "scripts/aws/recovery/smiot_recover.py"
    spec = importlib.util.spec_from_file_location("smiot_local_guard", path)
    import sys
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    code, result = module.execute(module.LinuxHost(), incident_id, False,
                                  say=lambda line: LOG.info("guard incident=%s %s", incident_id, module.redact(line)))
    return {**result, "exit_code": code}


def investigate_pending(db):
    """Post-recovery AI work is independent of detection and guarded execution."""
    from pymongo import ReturnDocument
    report = db.agent_recovery_reports.find_one_and_update(
        {"source": "local_supervisor", "agent_status": "pending"},
        {"$set": {"agent_status": "running", "updated_at": utc()}},
        return_document=ReturnDocument.AFTER)
    if not report:
        return
    try:
        from agent.live_recovery import investigate, snapshot_for
        from agent.telemetry_reconcile import audit_recent
        guard_id, incident_id = report["guard_id"], report["incident_id"]
        snapshot = snapshot_for(guard_id)
        ai = investigate(guard_id, incident_id, snapshot)
        audit = audit_recent()
        db.agent_recovery_reports.update_one({"_id": report["_id"]}, {"$set": {
            "snapshot": snapshot, "agent": ai, "agent_status": ai.get("status", "partial"),
            "reconciliation": {"groups": len(audit), "missing": sum(int(x.get("missing_count") or 0) for x in audit)},
            "completed_at": utc()}})
    except Exception as exc:
        db.agent_recovery_reports.update_one({"_id": report["_id"]}, {"$set": {
            "agent_status": "error", "error": type(exc).__name__, "completed_at": utc()}})
        LOG.warning("post_recovery_investigation_failed incident=%s error=%s", report["incident_id"], type(exc).__name__)


class Supervisor:
    def __init__(self, settings, journal, probes, store, recover=guarded_recover, clock=time.time):
        self.settings, self.journal, self.probes = settings, journal, probes
        self.store, self.recover, self.clock = store, recover, clock

    def emit(self, name, check, entry, **fields):
        event = {"event": name, "check": check, "incident_id": entry["incident_id"],
                 "kind": entry["kind"], "created_at": utc(self.clock()).isoformat(), **fields}
        self.journal.event(event)
        LOG.info("local_monitor event=%s check=%s incident=%s", name, check, entry["incident_id"])

    def tick(self):
        now = self.clock()
        observations = self.probes()
        checks = self.journal.state["checks"]
        for name, observation in observations.items():
            entry = checks.setdefault(name, {"failures": 0, "incident_id": None})
            entry["observation"] = observation
            entry["checked_at"] = utc(now).isoformat()
            if observation.get("ok") is False:
                entry["failures"] += 1
                if entry["failures"] >= self.settings.failures_required and not entry["incident_id"]:
                    entry.update(incident_id=f"INC-SMIOT-LOCAL-{uuid.uuid4().hex[:16].upper()}",
                                 kind=observation["kind"], detected_at=now, attempted=False)
                    self.emit("detected", name, entry, observation=observation)
            elif observation.get("ok") is True:
                entry["failures"] = 0
                if entry["incident_id"] and self.can_close(name, entry, observations):
                    verification = {"verified": True, "source": "local_supervisor",
                                    "checked_at": utc(now).isoformat(), "verified_at": utc(now).isoformat(),
                                    "fresh_telemetry": observations.get("telemetry", {}).get("ok") is True,
                                    "latest_telemetry_at": observations.get("telemetry", {}).get("latest_at"),
                                    "http_status": (observations.get("app", {}).get("health") or {}).get("http_status"),
                                    "newest_sample_age_s": observations.get("telemetry", {}).get("age_seconds"),
                                    "healthz": observations.get("app", {}).get("health"), "checks": observations,
                                    "duration_seconds": max(0, now - entry["detected_at"])}
                    self.emit("recovered", name, entry, verification=verification)
                    entry.update(incident_id=None, attempted=False)
        self.journal.save()  # persist detection BEFORE a potentially long action
        app = checks.get("app", {})
        maintenance = Path("/etc/smiot/maintenance").exists() or Path("/run/smiot-deploy.lock").exists()
        if (app.get("incident_id") and not app.get("attempted") and self.settings.auto_recover
                and not maintenance and observations["app"].get("unit") in {"inactive", "failed"}
                and observations.get("mongodb", {}).get("ok") is True
                and observations.get("mqtt", {}).get("ok") is True
                and now - self.journal.state.get("last_attempt_at", 0) >= self.settings.cooldown):
            app["attempted"] = True
            self.journal.state["last_attempt_at"] = now
            self.journal.save()
            self.emit("action_requested", "app", app, action="APP_START")
            try:
                result = self.recover(app["incident_id"])
            except Exception as exc:
                result = {"status": "refused", "detail": "guard_exception", "error": type(exc).__name__}
            self.emit("action_result", "app", app, result=result)
        try:
            self.journal.flush(self.store)
            self.store.heartbeat(self.journal.state, self.clock())
        except Exception as exc:
            LOG.warning("local_monitor_storage_pending error=%s", type(exc).__name__)
        self.journal.save()
        return observations

    @staticmethod
    def can_close(name, entry, observations):
        if entry.get("observation", {}).get("verification_owner") == "device_detector":
            return False
        if name != "app":
            if name in {"mongodb", "mqtt", "telemetry"}:
                return all(observations.get(key, {}).get("ok") is True for key in ("mongodb", "mqtt", "telemetry"))
            return True
        telemetry = observations.get("telemetry", {})
        stamp = telemetry.get("latest_at")
        if not stamp:
            return False
        return (observations.get("mongodb", {}).get("ok") is True
                and observations.get("mqtt", {}).get("ok") is True
                and telemetry.get("ok") is True
                and datetime.fromisoformat(stamp).timestamp() > entry["detected_at"])


def main():
    from dotenv import load_dotenv
    load_dotenv(os.getenv("SMIOT_ENV_FILE", "/etc/smiot/app.env"))
    from pymongo import MongoClient
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings(state_dir=Path(os.getenv("SMIOT_SUPERVISOR_STATE_DIR", "/var/lib/smiot/supervisor")),
                        auto_recover=os.getenv("SMIOT_LOCAL_AUTO_RECOVERY", "false").lower() == "true")
    db = MongoClient(os.environ["MONGODB_URI"], appname="smiot-local-supervisor",
                     serverSelectionTimeoutMS=3000)[os.getenv("MONGODB_DATABASE", "smiot")]
    journal = Journal(settings.state_dir)
    supervisor = Supervisor(settings, journal, Probes(db, settings), MongoStore(db))
    # systemd provides the one-process guarantee; flock also prevents manual duplicates.
    import fcntl
    with (settings.state_dir / "supervisor.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Guard verification can take longer than one probe interval. Publish
        # liveness independently so the UI does not misreport supervisor death.
        import threading
        def heartbeat():
            while True:
                try:
                    snapshot = json.loads(json.dumps(journal.state, default=str))
                    supervisor.store.heartbeat(snapshot, time.time())
                except Exception:
                    pass
                time.sleep(settings.interval)
        threading.Thread(target=heartbeat, name="supervisor-liveness", daemon=True).start()
        def investigation_worker():
            while True:
                try:
                    investigate_pending(db)
                except Exception as exc:
                    LOG.warning("agent_worker_failed error=%s", type(exc).__name__)
                time.sleep(15)
        threading.Thread(target=investigation_worker, name="post-recovery-agent", daemon=True).start()
        while True:
            try:
                supervisor.tick()
            except Exception:
                LOG.exception("supervisor_tick_failed")
            time.sleep(settings.interval)


if __name__ == "__main__":
    main()
