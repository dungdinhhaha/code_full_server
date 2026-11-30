"""Kho MongoDB cho agent: nhật ký sự kiện, lượt chạy, và nguồn đọc hồ sơ.

Rào chắn:
- Chỉ ghi vào collection tên `agent_*` (kiểm trong mã). Nên dùng thêm tài khoản MongoDB chỉ đọc cho
  dữ liệu nghiệp vụ, vì rào chắn trong mã không thay được phân quyền ở cơ sở dữ liệu.
- Địa chỉ lấy từ AGENT_MONGO_URI, không bao giờ dùng MONGODB_URI của ứng dụng.
- Mặc định chỉ nhận máy cục bộ.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

from agent.core import redact

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
INCIDENT_FIELDS = ("zone_id", "observed_fault", "lot_mapping_source",
                   "_id", "kind", "status", "farm_key", "node_id", "synthetic", "opened_by", "opened_at",
                   "detected_at", "fault_started_at", "recovered_at", "monitor_id", "workflow_id",
                   "recovery_verification", "timeline", "scenario_run_id", "lot_id", "impact", "evidence")


class RunAlreadyActive(RuntimeError):
    pass


def check_uri(uri: str | None, allow_remote: bool = False) -> str:
    if not uri:
        raise ValueError("thiếu AGENT_MONGO_URI")
    if not uri.startswith(("mongodb://", "mongodb+srv://")):
        raise ValueError("địa chỉ MongoDB không hợp lệ")
    hosts_part = uri.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].rsplit("@", 1)[-1]
    hosts = {h.rsplit(":", 1)[0].strip("[]") if h.count(":") <= 1 or h.startswith("[") else h
             for h in hosts_part.split(",")}
    remote = uri.startswith("mongodb+srv://") or not hosts <= LOCAL_HOSTS
    if remote and not allow_remote:
        raise ValueError("từ chối máy chủ MongoDB ở xa (cần cho phép rõ ràng)")
    return uri


def connect(allow_remote: bool = False, db_name: str | None = None):
    from pymongo import MongoClient

    uri = check_uri(os.getenv("AGENT_MONGO_URI"), allow_remote)
    client = MongoClient(uri, serverSelectionTimeoutMS=4000, tz_aware=True)
    return client[db_name or os.getenv("AGENT_MONGO_DB", "smiot_agent_dev")]


def own(db, name: str):
    """Collection được phép ghi."""
    if not name.startswith("agent_"):
        raise PermissionError(f"agent không được ghi vào {name}")
    return db[name]


def ensure_indexes(db) -> None:
    own(db, "agent_events").create_index([("run_id", 1), ("seq", 1)], unique=True, name="run_seq_unique")
    own(db, "agent_runs").create_index(
        [("incident_id", 1)], unique=True, name="one_active_run_per_incident",
        partialFilterExpression={"status": "running"})
    own(db, "agent_runs").create_index([("incident_id", 1), ("started_at", -1)], name="runs_by_incident")


def start_run(db, run_id: str, incident_id: str, provider: str) -> None:
    from pymongo.errors import DuplicateKeyError

    try:
        own(db, "agent_runs").insert_one({"_id": run_id, "incident_id": incident_id, "provider": provider,
                                          "status": "running", "started_at": datetime.now(timezone.utc)})
    except DuplicateKeyError:
        existing = db["agent_runs"].find_one({"_id": run_id})
        if existing and existing.get("status") == "running":
            return  # tiếp tục đúng lượt này
        raise RunAlreadyActive(f"hồ sơ {incident_id} đang có một lượt chạy") from None


def finish_run(db, run_id: str, report: dict) -> None:
    own(db, "agent_runs").update_one({"_id": run_id}, {"$set": {
        "status": "done" if report.get("stop_reason") == "completed" else "failed",
        "stop_reason": report.get("stop_reason"), "conclusions": report.get("conclusions"),
        "summary": redact(report.get("summary")), "finished_at": datetime.now(timezone.utc)}})


class MongoEventLog:
    """Cùng giao diện read/append như EventLog dạng file."""

    def __init__(self, db, run_id: str):
        self.db, self.run_id = db, run_id
        self.path = f"mongodb:agent_events/{run_id}"

    def read(self) -> list[dict]:
        rows = self.db["agent_events"].find({"run_id": self.run_id}, {"_id": 0}).sort("seq", 1)
        return [{"seq": r["seq"], "at": r["at"], "kind": r["kind"], "payload": r["payload"]} for r in rows]

    def append(self, kind: str, payload: dict) -> dict:
        events = self.read()
        event = {"seq": (events[-1]["seq"] if events else 0) + 1,
                 "at": datetime.now(timezone.utc).isoformat(), "kind": kind, "payload": redact(payload)}
        # Chỉ mục duy nhất (run_id, seq): hai tiến trình cùng ghi thì tiến trình sau bị lỗi.
        own(self.db, "agent_events").insert_one({"run_id": self.run_id, **event})
        return event


def plain(value: Any) -> Any:
    """datetime/ObjectId -> chuỗi, để băm và lưu bằng chứng ổn định."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    if isinstance(value, datetime):
        stamp = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc).isoformat()
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


class MongoSource:
    """Đọc hồ sơ và sổ lệnh trực tiếp. Chi tiết lần chạy workflow nằm ở Datadog nên ở đây chỉ đọc bản
    chụp trong `agent_workflow_snapshots`; chưa có thì báo `unavailable`, không coi là không có lần chạy."""

    def __init__(self, db, incident_id: str):
        self.db, self.incident_id = db, incident_id

    def section(self, name: str) -> Any:
        try:
            return self._section(name)
        except ConnectionError:
            raise
        except Exception as exc:
            raise ConnectionError(f"{name} không đọc được: {type(exc).__name__}") from None

    def _section(self, name: str) -> Any:
        if name == "incident":
            row = self.db["operational_incidents"].find_one({"_id": self.incident_id},
                                                            {k: 1 for k in INCIDENT_FIELDS})
            if row is None:
                return None
            row = plain(row)
            row["evidence"] = row.get("evidence") or {}
            return row
        if name == "action_ledger":
            return plain(list(self.db["action_ledger"].find(
                {"incident_id": self.incident_id}, {"action": 1, "command_id": 1, "state": 1, "created_at": 1, "published_at": 1,
                                                      "acknowledged_at": 1, "verified_at": 1, "ack_kind": 1}).limit(200)))
        if name == "workflow_runs":
            snapshot = self.db["agent_workflow_snapshots"].find_one({"_id": self.incident_id})
            if snapshot is None:
                raise ConnectionError("chưa có bản chụp lần chạy workflow")
            return plain(snapshot.get("runs") or [])
        if name in ("telemetry", "command_candidates", "evidence_links"):
            row = self.db["operational_incidents"].find_one(
                {"_id": self.incident_id},
                {"farm_key": 1, "node_id": 1, "opened_at": 1, "recovered_at": 1, "evidence.action_command_ids": 1}) or {}
            if name == "evidence_links":
                return plain(list(self.db["incident_evidence_links"].find({"incident_id": self.incident_id},
                                                                          {"_id": 0})))
            if name == "command_candidates":
                ids = (row.get("evidence") or {}).get("action_command_ids") or []
                return plain([{"collection": "operational_decisions", "command_id": d["_id"],
                               "incident_id": d.get("incident_id"), "farm_key": d.get("farm_key"),
                               "node_id": d.get("node_id"), "at": d.get("created_at")}
                              for d in self.db["operational_decisions"].find({"_id": {"$in": ids}})])
            if not row.get("opened_at") or not row.get("recovered_at"):
                raise ConnectionError("ho so thieu moc de lay so do")
            query = {"meta.farm_key": row.get("farm_key"), "meta.node_id": row.get("node_id"),
                     "meta.measurement_type": "node",
                     "timestamp": {"$gte": row["opened_at"] - timedelta(minutes=5),
                                   "$lte": row["recovered_at"] + timedelta(minutes=10)}}
            rows = self.db["telemetry"].find(query, {"timestamp": 1, "readings.soil_hum": 1, "_id": 0}) \
                .sort("timestamp", 1).limit(5000)
            return plain([[r["timestamp"], (r.get("readings") or {}).get("soil_hum")] for r in rows])
        if name == "logs":
            # Ban chup ket qua tim log; chua co thi la "chua tim", khong phai "khong thay".
            snapshot = self.db["agent_log_snapshots"].find_one({"_id": self.incident_id})
            return plain(snapshot.get("logs")) if snapshot else None
        if name == "bits_result":
            return None
        if name == "similar_incidents":
            kind = (self.db["operational_incidents"].find_one({"_id": self.incident_id}, {"kind": 1}) or {}).get("kind")
            return plain(list(self.db["operational_incidents"].find(
                {"kind": kind}, {"kind": 1, "status": 1, "farm_key": 1, "opened_at": 1, "recovered_at": 1,
                                 "opened_by": 1, "scenario_run_id": 1}).sort("opened_at", -1).limit(30)))
        if name == "lessons":
            return plain(list(self.db["agent_lessons"].find({}).limit(100)))
        raise ConnectionError(f"không có nguồn {name}")
