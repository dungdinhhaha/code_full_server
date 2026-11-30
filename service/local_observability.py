"""SMIOT observability on MongoDB; no external monitoring service required."""
from __future__ import annotations

import math
import queue
import threading
import time
from datetime import datetime, timezone, timedelta
from typing import Any

_queue: queue.Queue = queue.Queue(maxsize=5000)
_lock = threading.Lock()
_worker = None
_last: dict = {}


def _store_worker():
    from service.mongodb_store import database
    indexed = False
    while True:
        name, row = _queue.get()
        try:
            db = database()
            if not indexed:
                for collection in ("local_metric_samples", "local_trace_spans", "local_incident_logs"):
                    db[collection].create_index("timestamp", expireAfterSeconds=30 * 86400)
                    db[collection].create_index([("incident_id", 1), ("timestamp", 1)])
                db["local_metric_samples"].create_index([("metric", 1), ("timestamp", 1)])
                indexed = True
            db[name].insert_one(row)
        except Exception:
            # Telemetry/commands must never block on the monitoring database.
            pass
        finally:
            _queue.task_done()


def record_local(collection: str, row: dict) -> bool:
    global _worker
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_store_worker, name="local-observability", daemon=True)
            _worker.start()
    try:
        _queue.put_nowait((collection, {"timestamp": datetime.now(timezone.utc), **row}))
        return True
    except queue.Full:
        return False


def record_metric(metric: str, value: Any, tags=(), *, count=False) -> bool:
    try:
        number = float(value)
        if not math.isfinite(number):
            return False
    except (ValueError, TypeError):
        return False
    dims = dict(str(tag).split(":", 1) for tag in tags if ":" in str(tag))
    key = metric, tuple(sorted(dims.items()))
    now = time.monotonic()
    with _lock:
        previous = _last.get(key)
        if not count and previous and previous[1] == number and now - previous[0] < 30:
            return False
        _last[key] = now, number
    return record_local("local_metric_samples", {"metric": metric, "value": number,
                        "tags": dims, "type": "count" if count else "gauge", "source": "smiot_local"})


def _epoch(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or timezone.utc).timestamp()
    return None


def read_monitor_overview(ids=(), *, db=None) -> dict:
    from service.incident_blackbox import CASES
    from service.mongodb_store import database
    result = {"available": False, "fetched_at": time.time(), "source": "SMIOT / MongoDB",
              "monitors": {}, "counts": {x: 0 for x in ("Alert", "Warn", "No Data", "OK")}, "missing_ids": [], "total": 0}
    try:
        db = db if db is not None else database()
        supervisor = db["supervisor_state"].find_one({"_id": "local"}) or {}
        stamp = _epoch(supervisor.get("checked_at"))
        alive = stamp is not None and 0 <= time.time() - stamp < 120
        for case in CASES.values():
            identifier = str(case.get("monitor_id") or case["kind"])
            if ids and identifier not in {str(x) for x in ids}:
                continue
            active = db["operational_incidents"].find_one({"kind": case["kind"],
                "status": {"$in": ["open", "holding", "recovering"]}}, sort=[("opened_at", -1)])
            # Historical success is never evidence that the current detector is healthy.
            observed = False
            if alive:
                from service.local_supervisor import METRIC_RULES
                metrics = [m for m, rule in METRIC_RULES.items() if rule[0] == case["kind"]]
                if metrics:
                    observed = db["local_metric_samples"].find_one({"metric": {"$in": metrics},
                        "type": "gauge", "timestamp": {"$gte": datetime.now(timezone.utc) - timedelta(seconds=180)}}) is not None
                elif case["kind"] == "service_down":
                    observed = bool((supervisor.get("checks") or {}).get("app"))
                elif case["kind"] == "dependency_degraded":
                    checks = supervisor.get("checks") or {}
                    observed = all(checks.get(k) for k in ("mongodb", "mqtt"))
            state = "Alert" if active else "OK" if observed else "No Data"
            result["monitors"][identifier] = {"id": identifier, "name": case.get("title", case["kind"]),
                "state": state, "overall_state": state, "source": "local",
                "modified": _epoch((active or {}).get("opened_at")) or stamp,
                "overall_state_modified": _epoch((active or {}).get("opened_at")) or stamp}
            result["counts"][state] += 1
        result["available"] = True
        result["total"] = len(result["monitors"])
        result["missing_ids"] = [str(i) for i in ids if str(i) not in result["monitors"]]
        result["supervisor_alive"] = alive
    except Exception as exc:
        result["reason"] = type(exc).__name__
    return result


def read_incident_snapshot(incident: dict, *, db=None) -> dict:
    from service.mongodb_store import database
    now = datetime.now(timezone.utc)
    opened = incident.get("opened_at") or incident.get("detected_at") or now
    if not isinstance(opened, datetime):
        opened = now
    opened = opened.replace(tzinfo=opened.tzinfo or timezone.utc)
    end = incident.get("recovered_at") or now
    if not isinstance(end, datetime):
        end = now
    end = end.replace(tzinfo=end.tzinfo or timezone.utc)
    start, stop = opened - timedelta(minutes=15), min(now, end + timedelta(minutes=15))
    iid = str(incident.get("incident_id") or incident.get("_id") or "")
    result = {"available": False, "fetched_at": now.timestamp(), "source": "SMIOT / MongoDB",
              "window_start": start.timestamp(), "window_end": stop.timestamp(), "logs": [],
              "traces": [], "events": [], "series": [], "soil_series": [], "monitor_id": None,
              "keys_configured": True, "monitor_state": "UNKNOWN", "metric": "Số đo nội bộ SMIOT"}
    try:
        db = db if db is not None else database()
        scope = {"incident_id": iid}
        for name, target in (("local_incident_logs", "logs"), ("local_trace_spans", "traces"),
                             ("local_monitor_events", "events")):
            rows = list(db[name].find(scope).sort("timestamp", -1).limit(120))
            for row in rows:
                row["_id"] = str(row.get("_id", ""))
                row.setdefault("message", row.get("event") or row.get("operation") or row.get("summary", ""))
                row.setdefault("ts", _epoch(row.get("timestamp")))
                row.setdefault("service", "SMIOT")
                row.setdefault("title", row["message"])
            result[target] = rows
        farm, node = incident.get("farm_key"), incident.get("node_id")
        if farm and farm != "_system":
            query = {"meta.farm_key": farm, "meta.measurement_type": "node", "timestamp": {"$gte": start, "$lte": stop}}
            if node is not None:
                try:
                    query["meta.node_id"] = int(str(node).replace("node", ""))
                except ValueError:
                    result["soil_error"] = "invalid_node_id"
            for row in db["telemetry"].find(query, {"timestamp": 1, "readings.soil_hum": 1}).sort("timestamp", 1).limit(800):
                value = (row.get("readings") or {}).get("soil_hum")
                if value is not None:
                    result["soil_series"].append([_epoch(row["timestamp"]), value])
        result["soil_query"] = "MongoDB telemetry · độ ẩm đất đúng farm/node"
        result["available"] = True
        result["monitor_name"] = "Hồ sơ sự cố SMIOT"
        result["monitor_state"] = ("OK" if incident.get("status") in {"closed", "recovered"}
            and (incident.get("recovery_verification") or incident.get("recovery_evidence") or incident.get("recovered_at"))
            else "Alert" if incident.get("status") in {"open", "holding", "recovering"} else "UNKNOWN")
        result["monitor"] = {"overall_state": result["monitor_state"], "query": "operational_incidents"}
        metric = {"soil_humidity_flatline": "smiot.telemetry.sensor_flatline", "false_offline": "smiot.telemetry.status_mismatch",
                  "soil_humidity_spike": "smiot.crop.soil_moisture.review_required"}.get(incident.get("kind"))
        if metric:
            query = {"metric": metric, "timestamp": {"$gte": start, "$lte": stop}}
            if farm and farm != "_system":
                query["tags.farm"] = farm
            if node is not None:
                query["tags.node"] = str(node).replace("node", "")
            result["series"] = [[_epoch(row["timestamp"]), row["value"]]
                for row in db["local_metric_samples"].find(query).sort("timestamp", 1).limit(800)]
            result["metric"] = metric
        if not result["series"]:
            result["metric_error"] = "no_recorded_local_samples"
    except Exception as exc:
        result["reason"] = type(exc).__name__
    return result


get_incident_snapshot = read_incident_snapshot
get_monitor_overview = read_monitor_overview
