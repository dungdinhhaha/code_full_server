"""Restore only an identified S2 simulator run and verify its new samples."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from uuid import uuid4

from service.farm_registry import FARM_KEYS
from service.mongodb_store import database
from service.w7_soil_agent import _number


def request_profile_restore(incident: dict, report: dict) -> bool:
    flags = ("SMIOT_DEMO_MODE", "SMIOT_W7_AUTO_PROFILE_RESTORE")
    if any(os.getenv(flag, "").strip().lower() not in {"1", "true", "yes", "on"} for flag in flags):
        return False
    # Give the monitor a bounded observation window during a synthetic drill.
    # The default remains immediate; the demo environment can opt into a delay.
    try:
        min_fault_seconds = max(0, min(300, int(os.getenv("SMIOT_W7_MIN_FAULT_SECONDS", "0"))))
    except ValueError:
        min_fault_seconds = 0
    opened_at = incident.get("opened_at")
    if min_fault_seconds and isinstance(opened_at, datetime):
        if opened_at.tzinfo is None:
            opened_at = opened_at.replace(tzinfo=timezone.utc)
        if (datetime.now(timezone.utc) - opened_at).total_seconds() < min_fault_seconds:
            return False
    evidence = report.get("evidence") or {}
    flow = _number(evidence.get("water_flow_lpm"))
    baseline = _number(evidence.get("baseline_soil_humidity_pct"))
    if (report.get("classification") != "synthetic_sensor_spike"
            or evidence.get("irrigation_commanded") is not False
            or flow is None or not 0 <= flow <= 0.1
            or baseline is None or not 0 <= baseline <= 100):
        return False
    incident_id = incident.get("_id")
    farm = incident.get("farm_key")
    node = incident.get("node_id")
    run_id = incident.get("scenario_run_id")
    if (not incident_id or farm not in FARM_KEYS or node not in (1, 2) or not run_id
            or report.get("incident_id") != incident_id or report.get("scenario_run_id") != run_id
            or report.get("farm_key") != farm or report.get("node_id") != node
            or report.get("synthetic") is not True):
        return False
    db = database()
    scope = {"farm_key": farm, "node_id": node, "synthetic": True}
    if not db.scenario_runs.find_one({"_id": run_id, "scenario_code": "S2", "status": "started",
                                      "source": "smiot_demo_stream", **scope}):
        return False
    command_id = f"w7-stop-{uuid4().hex}"
    requested_at = datetime.now(timezone.utc)
    request = {"command_id": command_id, "requested_at": requested_at,
               "baseline_soil_humidity_pct": baseline, "status": "stop_requested"}
    changed = db.operational_incidents.update_one(
        {"_id": incident_id, "scenario_run_id": run_id, "kind": "soil_humidity_spike",
         "status": {"$in": ["open", "holding"]}, "w7_profile_recovery": {"$exists": False}, **scope},
        {"$set": {"w7_profile_recovery": request}},
    )
    if not changed.modified_count:
        return False
    from service import mqtt as mqtt_service
    command = {"action": "STOP_SCENARIO", "scenario_run_id": run_id, "command_id": command_id,
               "incident_id": incident_id, "farm_key": farm, "node_id": node,
               "source": "w7_soil_agent", "synthetic": True}
    try:
        client = mqtt_service.mqtt_client
        sent = client is not None and client.publish(
            "farm/demo/control", json.dumps(command, separators=(",", ":")), qos=1
        ).rc == 0
    except Exception:
        sent = False
    if not sent:
        db.operational_incidents.update_one(
            {"_id": incident_id, "w7_profile_recovery.command_id": command_id,
             "w7_profile_recovery.status": "stop_requested"},
            {"$set": {"w7_profile_recovery.status": "publish_failed"}},
        )
    return bool(sent)


def verify_pending_profiles(farm_key: str) -> None:
    if farm_key not in FARM_KEYS:
        return
    db = database()
    for inc in db.operational_incidents.find(
        {"farm_key": farm_key, "kind": "soil_humidity_spike", "synthetic": True,
         "status": "recovering", "w7_profile_recovery.status": "stop_requested"}
    ).limit(4):
        _verify_profile(db, inc)


def _verify_profile(db, incident: dict) -> bool:
    farm, node, run = (incident[key] for key in ("farm_key", "node_id", "scenario_run_id"))
    request = incident["w7_profile_recovery"]
    ack = db.scenario_run_events.find_one({
        "scenario_run_id": run, "command_id": request["command_id"], "incident_id": incident["_id"],
        "farm_key": farm, "node_id": node, "status": "stopped", "applied": True,
        "source": "smiot_demo_stream", "ack_at": {"$gte": request["requested_at"]},
    })
    if not ack:
        return False
    samples = list(db.telemetry.find({
        "meta.farm_key": farm, "meta.node_id": node, "meta.measurement_type": "node",
        "timestamp": {"$gt": ack["ack_at"]}, "source.source": "smiot_demo_stream",
    }, {"timestamp": 1, "readings.soil_hum": 1, "source.scenario_run_id": 1})
        .sort("timestamp", -1).limit(3))
    if len({row["timestamp"] for row in samples}) != 3:
        return False
    baseline = request["baseline_soil_humidity_pct"]
    for row in samples:
        value = _number((row.get("readings") or {}).get("soil_hum"))
        if ((row.get("source") or {}).get("scenario_run_id")
                or value is None or not 0 <= value <= 100 or abs(value - baseline) >= 15):
            return False
    verified_at = samples[0]["timestamp"]
    proof = {"verified": True, "method": "w7_matching_stop_ack_and_three_normal_samples",
             "scenario_run_id": run, "command_id": request["command_id"], "sample_count": 3,
             "sample_timestamps": [row["timestamp"] for row in reversed(samples)],
             "verified_at": verified_at, "farm_key": farm, "node_id": node, "synthetic": True}
    result = db.operational_incidents.update_one(
        {"_id": incident["_id"], "status": "recovering", "farm_key": farm,
         "node_id": node, "scenario_run_id": run,
         "w7_profile_recovery.command_id": request["command_id"],
         "w7_profile_recovery.status": "stop_requested"},
        {"$set": {"status": "recovered", "recovered_at": verified_at, "updated_at": verified_at,
                  "recovery_verification": proof, "w7_profile_recovery.status": "verified"}},
    )
    if result.modified_count:
        db.scenario_runs.update_one(
            {"_id": run, "farm_key": farm, "node_id": node, "status": "stopped"},
            {"$set": {"status": "recovered", "recovered_at": verified_at, "recovery_verification": proof}},
        )
    return bool(result.modified_count)
