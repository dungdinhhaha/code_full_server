"""Evidence rules and farm-scoped safeguards for synthetic W7 soil drills."""
from __future__ import annotations

import os
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from uuid import uuid4

from service.farm_registry import FARM_KEYS


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _fresh(sample: Mapping[str, Any], now: datetime, limit_s: int) -> bool:
    stamp = sample.get("timestamp") or sample.get("measured_at") or sample.get("received_at")
    if not isinstance(stamp, datetime):
        if not isinstance(stamp, str):
            return False
        try:
            stamp = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return 0 <= (now - stamp.astimezone(timezone.utc)).total_seconds() <= limit_s


def _timestamp(sample: Mapping[str, Any]) -> datetime | None:
    stamp = sample.get("timestamp") or sample.get("measured_at") or sample.get("received_at")
    if isinstance(stamp, str):
        try:
            stamp = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(stamp, datetime):
        return None
    return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)


def diagnose(samples: list[Mapping[str, Any]], *, farm_key: str, node_id: int,
             baseline: float | None, wet_limit_pct: float | None, dry_limit_pct: float | None,
             irrigation_commanded: bool | None, water_flow_lpm: float | None,
             scenario_code: str | None = None, synthetic: bool = True,
             now: datetime | None = None, freshness_limit_s: int = 120) -> dict[str, Any]:
    """Classify scoped observations and return a bounded recommendation."""
    now = now or datetime.now(timezone.utc)
    if farm_key not in FARM_KEYS or node_id not in (1, 2):
        return {"classification": "unknown_scope", "action": "none", "reason": "farm_or_node_unrecognized"}
    # Missing agronomic limits disable wet/dry policy actions, but do not prevent
    # source-integrity diagnosis of a known synthetic S2 profile.
    thresholds_known = (_number(wet_limit_pct) is not None and _number(dry_limit_pct) is not None
                        and 0 <= float(dry_limit_pct) < float(wet_limit_pct) <= 100)
    target_rows: list[tuple[datetime, Mapping[str, Any], float]] = []
    neighbor_rows: list[tuple[datetime, Mapping[str, Any], float]] = []
    seen_target: set[str] = set()
    seen_neighbor: set[str] = set()
    neighbor_id = node_id + 1 if node_id == 1 else node_id - 1
    for sample in samples:
        if not isinstance(sample, Mapping) or sample.get("farm_key") != farm_key:
            continue
        stamp = _timestamp(sample)
        if stamp is None or not _fresh(sample, now, freshness_limit_s):
            continue
        value = _number(sample.get("soil_humidity_pct", sample.get("soil_humidity")))
        if value is None or not 0 <= value <= 100:
            continue
        raw_node = str(sample.get("node_id") or sample.get("node") or "").lower().replace("node", "").strip()
        try:
            sample_node = int(raw_node)
        except ValueError:
            continue
        identity = str(sample.get("sequence") or sample.get("sample_sequence") or stamp.isoformat())
        rows, seen = (target_rows, seen_target) if sample_node == node_id else (neighbor_rows, seen_neighbor) if sample_node == neighbor_id else (None, None)
        if rows is None or identity in seen:
            continue
        seen.add(identity)
        rows.append((stamp, sample, value))
    target_rows.sort(key=lambda item: item[0])
    neighbor_rows.sort(key=lambda item: item[0])
    if len(target_rows) < 2:
        return {"farm_key": farm_key, "node_id": node_id, "classification": "stale_or_insufficient",
                "action": "check_publish_path", "evidence": {"fresh_target_samples": len(target_rows),
                "fresh_neighbor_samples": len(neighbor_rows),
                "required_freshness_seconds": freshness_limit_s}, "synthetic": bool(synthetic)}

    latest = target_rows[-1][2]
    neighbor_wet = bool(thresholds_known and neighbor_rows
                        and neighbor_rows[-1][2] >= float(wet_limit_pct))
    spike = baseline is not None and latest - baseline >= 15
    flow = _number(water_flow_lpm)
    leak_suspected = flow is not None and flow > 0.1 and irrigation_commanded is False
    evidence = {"fresh_target_samples": len(target_rows), "fresh_neighbor_samples": len(neighbor_rows),
                "target_sample_sequences": [str(r[1].get("sequence") or r[1].get("sample_sequence") or r[0].isoformat()) for r in target_rows],
                "latest_soil_humidity_pct": latest,
                "baseline_soil_humidity_pct": baseline, "neighbor_node_id": neighbor_id,
                "neighbor_latest_soil_humidity_pct": neighbor_rows[-1][2] if neighbor_rows else None,
                "water_flow_lpm": flow, "irrigation_commanded": irrigation_commanded,
                "scenario_code": scenario_code, "synthetic": bool(synthetic)}
    if thresholds_known and latest >= float(wet_limit_pct) and neighbor_wet:
        return {"farm_key": farm_key, "node_id": node_id, "classification": "corroborated_wet",
                "action": "block_farm_schedule", "evidence": evidence, "synthetic": bool(synthetic)}
    if leak_suspected:
        return {"farm_key": farm_key, "node_id": node_id, "classification": "suspected_local_leak",
                "action": "block_farm_schedule_and_offer_valve_lock", "evidence": evidence,
                "synthetic": bool(synthetic)}
    if spike and scenario_code == "S2" and synthetic:
        return {"farm_key": farm_key, "node_id": node_id, "classification": "synthetic_sensor_spike",
                "action": "restore_scenario_profile", "evidence": evidence, "synthetic": True}
    if thresholds_known and len(target_rows) >= 3 and all(row[2] <= float(dry_limit_pct) for row in target_rows[-3:]):
        return {"farm_key": farm_key, "node_id": node_id, "classification": "sustained_dry",
                "action": "propose_irrigation_for_operator_approval", "evidence": evidence,
                "synthetic": bool(synthetic)}
    if spike:
        return {"farm_key": farm_key, "node_id": node_id, "classification": "single_node_spike_unknown",
                "action": "inspect_sensor_and_hydraulics", "evidence": evidence,
                "synthetic": bool(synthetic)}
    if not thresholds_known:
        return {"farm_key": farm_key, "node_id": node_id, "classification": "threshold_profile_missing",
                "action": "request_approved_threshold_profile", "evidence": evidence,
                "synthetic": bool(synthetic)}
    return {"farm_key": farm_key, "node_id": node_id, "classification": "within_review_band",
            "action": "continue_monitoring", "evidence": evidence, "synthetic": bool(synthetic)}


def evaluate_incident_from_mongo(incident_id: str) -> dict[str, Any]:
    """Evaluate an active S2 incident after its sensor telemetry has been persisted."""
    from service.mongodb_store import collection
    incident = collection("operational_incidents").find_one(
        {"_id": str(incident_id), "kind": "soil_humidity_spike",
         "status": {"$in": ["open", "holding", "recovering"]}, "synthetic": True})
    if not incident:
        return {"status": "skipped", "reason": "active_synthetic_soil_spike_incident_required"}
    farm_key = str(incident.get("farm_key") or "")
    node_id = incident.get("node_id")
    run_id = str(incident.get("scenario_run_id") or "")
    if farm_key not in FARM_KEYS or node_id not in (1, 2) or not run_id:
        return {"status": "skipped", "reason": "incident_scope_or_run_missing"}
    run = collection("scenario_runs").find_one(
        {"_id": run_id, "farm_key": farm_key, "node_id": node_id,
         "scenario_code": "S2", "status": "started", "synthetic": True,
         "source": "smiot_demo_stream"})
    if not run:
        return {"status": "skipped", "reason": "exact_synthetic_s2_run_not_active"}

    rows = list(collection("telemetry").find(
        {"meta.farm_key": farm_key, "meta.measurement_type": "node",
         "meta.node_id": {"$in": [int(node_id), 2 if int(node_id) == 1 else 1]},
         "source.source": "smiot_demo_stream", "source.synthetic": True,
         "readings.soil_hum": {"$type": "number"}},
        {"_id": 0, "timestamp": 1, "meta": 1, "readings.soil_hum": 1,
         "source.sequence": 1, "source.sample_sequence": 1, "source.scenario_run_id": 1,
         "source.synthetic": 1, "source.source": 1},
    ).sort("timestamp", -1).limit(40))
    samples = []
    for row in rows:
        meta, source = row.get("meta") or {}, row.get("source") or {}
        samples.append({"farm_key": meta.get("farm_key"), "node_id": meta.get("node_id"),
                        "soil_humidity_pct": (row.get("readings") or {}).get("soil_hum"),
                        "timestamp": row.get("timestamp"),
                        "sequence": source.get("sequence", source.get("sample_sequence")),
                        "scenario_run_id": source.get("scenario_run_id"),
                        "synthetic": source.get("synthetic", False),
                        "source": source.get("source")})
    samples.reverse()
    started_at = _timestamp({"timestamp": run.get("started_at")})
    normal_history = [
        sample for sample in samples if sample.get("node_id") == node_id
        and not sample.get("scenario_run_id") and _timestamp(sample) is not None
        and (started_at is None or _timestamp(sample) < started_at)
    ]
    baseline_values = [float(sample["soil_humidity_pct"]) for sample in normal_history[-5:]
                       if _number(sample.get("soil_humidity_pct")) is not None]
    baseline = sorted(baseline_values)[len(baseline_values) // 2] if baseline_values else None

    wet_limit = dry_limit = None
    try:
        from service.incident_lifecycle import _irrigation_stage_context
        stage = _irrigation_stage_context(incident, datetime.now(timezone.utc))
        band = stage.get("soil_humidity_band")
        if stage.get("calibration_status") == "field_calibrated" and isinstance(band, dict):
            wet_limit, dry_limit = band.get("max"), band.get("min")
    except Exception:
        pass
    flow_lpm, irrigation_commanded = _fresh_virtual_water_context(farm_key)
    result = diagnose(
        samples, farm_key=farm_key, node_id=int(node_id), baseline=baseline,
        wet_limit_pct=wet_limit, dry_limit_pct=dry_limit,
        irrigation_commanded=irrigation_commanded, water_flow_lpm=flow_lpm,
        scenario_code="S2", synthetic=True,
    )
    latest = next((sample for sample in reversed(samples) if sample.get("node_id") == node_id), {})
    report = {**result, "incident_id": str(incident_id), "scenario_run_id": run_id,
              "latest_sample_sequence": latest.get("sequence"),
              "evaluated_at": datetime.now(timezone.utc), "source": "smiot_demo_stream",
              "analysis_source": "mongo_telemetry_after_ingest",
              "synthetic": True,
              "missing_evidence": (["field_calibrated_soil_band"] if wet_limit is None or dry_limit is None else [])
                  + (["irrigation_command_state"] if irrigation_commanded is None else [])
                  + (["fresh_flow_reading"] if flow_lpm is None else [])}
    prior = incident.get("w7_diagnosis") or {}
    prior_report = prior.get("report") or {}
    start_explanation = (prior_report.get("classification") != report.get("classification")
                         or not prior.get("ai_request_id"))
    update = {"$set": {
        "w7_diagnosis.report": report, "w7_diagnosis.updated_at": report["evaluated_at"],
        "w7_diagnosis.source": "mongo_telemetry_after_ingest", "w7_diagnosis.synthetic": True,
        "updated_at": report["evaluated_at"],
    }}
    if start_explanation:
        ai_request_id = uuid4().hex
        update["$set"]["w7_diagnosis.ai_request_id"] = ai_request_id
        update["$unset"] = {"w7_diagnosis.ai": ""}
    collection("operational_incidents").update_one(
        {"_id": str(incident_id), "farm_key": farm_key, "scenario_run_id": run_id,
         "status": {"$in": ["open", "holding", "recovering"]}},
        update)
    interlock_state = "not_required"
    if result.get("action") in {"block_farm_schedule", "block_farm_schedule_and_offer_valve_lock"}:
        try:
            block_farm_schedule(farm_key, str(incident_id), reason=result["classification"],
                                evidence=result.get("evidence") or {}, synthetic=True)
            interlock_state = "blocked"
        except RuntimeError:
            interlock_state = "disabled_or_demo_mode_off"
        except Exception:
            interlock_state = "failed"
        report["interlock_state"] = interlock_state
        collection("operational_incidents").update_one(
            {"_id": str(incident_id), "w7_diagnosis.report.evaluated_at": report["evaluated_at"]},
            {"$set": {"w7_diagnosis.report.interlock_state": interlock_state}})
    if (report.get("classification") == "synthetic_sensor_spike"
            and latest.get("scenario_run_id") == run_id
            and latest.get("source") == "smiot_demo_stream"
            and _number((report.get("evidence") or {}).get("water_flow_lpm")) is not None
            and (report.get("evidence") or {}).get("irrigation_commanded") is False):
        try:
            from service.w7_profile_recovery import request_profile_restore
            if request_profile_restore(incident, report):
                refreshed = collection("operational_incidents").find_one(
                    {"_id": str(incident_id)}, {"w7_profile_recovery": 1}) or {}
                collection("operational_incidents").update_one(
                    {"_id": str(incident_id), "w7_diagnosis.report.evaluated_at": report["evaluated_at"]},
                    {"$set": {"w7_diagnosis.profile_recovery": refreshed.get("w7_profile_recovery")}})
        except Exception:
            pass
    if start_explanation:
        threading.Thread(target=_explain_and_persist, args=(str(incident_id), ai_request_id, report),
                         name="w7-agent-explainer", daemon=True).start()
    return {"status": "evaluated", "incident_id": str(incident_id), "report": report}


def _fresh_virtual_water_context(farm_key: str, *, max_age_s: int = 120) -> tuple[float | None, bool | None]:
    """Read farm-scoped fresh synthetic flow and actuator feedback; unknown stays unknown."""
    flow_lpm = None
    commanded = None
    try:
        from service.mongodb_store import collection
        flow = collection("telemetry").find_one(
            {"meta.farm_key": farm_key, "meta.measurement_type": "flow",
             "source.source": "smiot_demo_stream", "source.synthetic": True,
             "timestamp": {"$gte": datetime.now(timezone.utc) - timedelta(seconds=max_age_s),
                           "$lte": datetime.now(timezone.utc)}},
            {"timestamp": 1, "readings": 1}, sort=[("timestamp", -1)])
        if flow and isinstance(flow.get("readings"), Mapping):
            readings = flow["readings"]
            values = [_number(readings.get(key)) for key in ("flow_f1", "flow_f2")]
            if all(value is not None and value >= 0 for value in values):
                flow_lpm = sum(values)
            pump1, pump2, valve = (readings.get("pump_line1_on"), readings.get("pump_line2_on"),
                                   readings.get("valve_open"))
            bool_values = (0, 1, False, True, "0", "1")
            if pump1 in bool_values and pump2 in bool_values and valve in bool_values:
                active = pump1 in (1, True, "1") or pump2 in (1, True, "1")
                valve_open = valve in (1, True, "1")
                if active and valve_open:
                    commanded = True
                elif not active and not valve_open:
                    # A fresh OFF readback is insufficient when a schedule or a
                    # farm-scoped actuator command is still pending/in flight.
                    busy = (collection("schedules").find_one(
                                {"farm_key": farm_key, "status": {"$in": ["running", "pending_run"]}},
                                {"_id": 1})
                            or collection("schedule_logs").find_one(
                                {"farm_key": farm_key, "status": "running"}, {"_id": 1})
                            or collection("action_ledger").find_one(
                                {"farm_key": farm_key, "state": {"$in": ["requested", "published"]},
                                 "updated_at": {"$gte": datetime.now(timezone.utc) - timedelta(seconds=max_age_s)}},
                                {"_id": 1}))
                    if not busy:
                        try:
                            from pages.home import state
                            in_flight = any(
                                item.get("farm_key") == farm_key and item.get("status") in {"pending", "unacknowledged"}
                                for item in (state.get("actuator_pending_by_command") or {}).values())
                        except Exception:
                            in_flight = True
                        if not in_flight:
                            commanded = False
    except Exception:
        pass
    return flow_lpm, commanded


def _explain_and_persist(incident_id: str, request_id: str, report: dict[str, Any]) -> None:
    """Run optional LLM explanation off the MQTT ingest thread; rules remain authoritative."""
    try:
        from agent.w7_diagnosis import explain
        explanation = explain(report)
        from service.mongodb_store import collection
        collection("operational_incidents").update_one(
            {"_id": incident_id, "w7_diagnosis.ai_request_id": request_id},
            {"$set": {"w7_diagnosis.ai": {**explanation, "snapshot_at": report["evaluated_at"]}}})
    except Exception:
        return


def block_farm_schedule(farm_key: str, incident_id: str, *, reason: str,
                        evidence: Mapping[str, Any], synthetic: bool) -> dict[str, Any]:
    """Persist an interlock consumed by the live schedule dispatch tick."""
    if farm_key not in FARM_KEYS or not incident_id or not synthetic:
        raise ValueError("W7 automatic interlock requires a known farm, incident, and synthetic source")
    from service.mongodb_store import collection
    if os.getenv("SMIOT_DEMO_MODE", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("W7 interlock is restricted to virtual-device demo mode")
    if os.getenv("SMIOT_W7_AUTO_INTERLOCK", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("automatic W7 interlock is disabled; enable SMIOT_W7_AUTO_INTERLOCK for demo drills")
    incident = collection("operational_incidents").find_one(
        {"_id": incident_id, "farm_key": farm_key, "synthetic": True,
         "status": {"$in": ["open", "holding", "recovering"]}}, {"scenario_run_id": 1})
    if not incident or not incident.get("scenario_run_id"):
        raise ValueError("W7 interlock requires an active synthetic incident correlated to a simulator run")
    now = datetime.now(timezone.utc)
    row = {"_id": f"w7:{farm_key}", "farm_key": farm_key, "incident_id": incident_id,
           "reason": reason[:120], "evidence": dict(evidence), "source": "w7_synthetic_agent",
           "synthetic": True, "state": "blocked", "created_at": now, "updated_at": now}
    collection("irrigation_interlocks").update_one(
        {"_id": row["_id"]}, {"$set": {key: value for key, value in row.items() if key != "_id"},
                              "$setOnInsert": {"_id": row["_id"]}}, upsert=True)
    return row


def schedule_is_blocked(farm_key: str) -> bool:
    if os.getenv("SMIOT_W7_AUTO_INTERLOCK", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        return False
    from service.mongodb_store import collection
    return bool(collection("irrigation_interlocks").find_one(
        {"_id": f"w7:{farm_key}", "state": "blocked", "synthetic": True}, {"_id": 1}))


def request_virtual_valve_lock(farm_key: str, incident_id: str, *, synthetic: bool) -> dict[str, Any]:
    """Request valve closed on the virtual PLC and persist command identity for ACK matching."""
    if farm_key not in FARM_KEYS or not incident_id or not synthetic:
        raise ValueError("valve lock is limited to a scoped synthetic incident")
    if os.getenv("SMIOT_DEMO_MODE", "false").strip().lower() not in {"1", "true", "yes", "on"}:
        raise RuntimeError("virtual PLC demo mode is not enabled")
    from service.mongodb_store import collection
    incident = collection("operational_incidents").find_one(
        {"_id": incident_id, "farm_key": farm_key, "synthetic": True,
         "status": {"$in": ["open", "holding", "recovering"]}}, {"_id": 1, "w7_diagnosis": 1})
    interlock = collection("irrigation_interlocks").find_one(
        {"_id": f"w7:{farm_key}", "incident_id": incident_id, "state": "blocked", "synthetic": True},
        {"_id": 1})
    if not incident or not interlock:
        raise ValueError("valve lock requires exact active synthetic incident and its active schedule interlock")
    report = (incident.get("w7_diagnosis") or {}).get("report") or {}
    if report.get("classification") not in {"suspected_local_leak", "corroborated_wet"}:
        raise ValueError("valve lock requires a persisted leak or corroborated-wet diagnosis")
    prior_lock = (incident.get("w7_valve_lock") or {})
    if prior_lock.get("status") in {"sending", "sent_waiting_ack", "acknowledged", "verified"}:
        raise ValueError("a W7 valve-lock command is already in progress or confirmed")
    from service import mqtt
    command_id = uuid4().hex
    command = {"action": "SET_VALVE", "valve_cmd": 0, "farm_key": farm_key,
               "incident_id": incident_id, "command_id": command_id,
               "source": "w7_soil_agent", "target": "smiot_virtual_plc", "synthetic": True}
    command = mqtt.prepare_actuator_command("farm/control", command, timeout_seconds=20)
    if command.get("command_id") != command_id:
        raise RuntimeError("virtual valve-lock command identity changed")
    sent_at = datetime.now(timezone.utc)
    stored = collection("operational_incidents").update_one(
        {"_id": incident_id, "farm_key": farm_key, "synthetic": True,
         "status": {"$in": ["open", "holding", "recovering"]},
         "w7_valve_lock.status": {"$nin": ["sending", "sent_waiting_ack", "acknowledged", "verified"]},
         "w7_diagnosis.report.classification": {"$in": ["suspected_local_leak", "corroborated_wet"]}},
        {"$set": {"w7_valve_lock": {"command_id": command_id, "farm_key": farm_key,
                                     "status": "sending", "sent_at": sent_at, "synthetic": True}}})
    if not stored.modified_count:
        raise ValueError("incident changed before valve command was recorded")
    published = mqtt.publish_mqtt("farm/control", command)
    collection("operational_incidents").update_one(
        {"_id": incident_id, "farm_key": farm_key, "w7_valve_lock.command_id": command_id,
         "w7_valve_lock.status": "sending"},
        {"$set": {"w7_valve_lock.status": "sent_waiting_ack" if published else "failed",
                  "w7_valve_lock.publish_result": bool(published),
                  "w7_valve_lock.updated_at": datetime.now(timezone.utc)}})
    if not published:
        raise RuntimeError("virtual valve-lock command publish failed")
    return {"status": "sent_waiting_ack", "command_id": command_id, "farm_key": farm_key,
            "action": "SET_VALVE", "valve_cmd": 0, "synthetic": True}


def record_valve_lock_ack(payload: Mapping[str, Any], *, source: str) -> bool:
    """Persist only exact farm, incident, and command ACK/readback for a W7 valve lock."""
    farm_key = str(payload.get("farm_key") or "")
    incident_id = str(payload.get("incident_id") or "")
    command_id = str(payload.get("command_id") or "")
    if farm_key not in FARM_KEYS or not incident_id or not command_id:
        return False
    from service.mongodb_store import collection
    incident = collection("operational_incidents").find_one(
        {"_id": incident_id, "farm_key": farm_key, "synthetic": True,
         "w7_valve_lock.command_id": command_id}, {"_id": 1})
    if not incident:
        return False
    outputs = payload.get("virtual_output") or payload.get("outputs") or {}
    observed = payload.get("valve_state", outputs.get("valve_state") if isinstance(outputs, Mapping) else None)
    explicit = payload.get("verified") is True or source == "device_readback"
    closed = observed in (0, False, "0", "closed", "CLOSED", "off", "OFF")
    verified = bool(explicit and closed)
    status = "verified" if verified else "failed" if observed is not None and not closed else "acknowledged"
    collection("operational_incidents").update_one(
        {"_id": incident_id, "farm_key": farm_key, "w7_valve_lock.command_id": command_id,
         "w7_valve_lock.status": {"$ne": "verified"}},
        {"$set": {"w7_valve_lock.status": status, "w7_valve_lock.ack_at": datetime.now(timezone.utc),
                  "w7_valve_lock.ack_source": source, "w7_valve_lock.observed_valve_state": observed,
                  "w7_valve_lock.verified": verified}})
    return True
