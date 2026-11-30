"""Nguồn đọc TRỰC TIẾP: MongoDB (hồ sơ, sổ lệnh, số đo) và Datadog (lần chạy workflow, nhật ký).

Chỉ đọc:
- MongoDB đi qua `ReadOnlyDB`, chỉ lộ `find` và `find_one`. Đây là chốt trong mã; tài khoản MongoDB
  vẫn có quyền ghi nếu cấu hình như vậy, nên chốt này không thay được phân quyền ở cơ sở dữ liệu.
- Datadog chỉ gửi GET tới đúng một máy chủ, không đi theo chuyển hướng.

Trung thực về phần thiếu:
- Đọc lỗi -> `unavailable`, không phải "không có".
- Đọc chưa hết trang -> `partial`.
- Tìm ra 0 dòng -> `partial`: log có thể đã quá hạn lưu, không kết luận được là không có.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from agent.mongo_store import MongoSource

PAGE_LIMIT = 1000
MAX_PAGES = 5
MIN_SILENCE_S = 60
SERVICE_QUERY = "service:smiot-smart-farm"
ENV_NAMES = {"MONGODB_URI": "AGENT_MONGO_URI", "MONGODB_DATABASE": "AGENT_MONGO_DB"}
_SECRET = re.compile(
    r"(?i)((?:token|password|passwd|secret|api[_-]?key|authorization|cookie)\S{0,3}[=:]\s*)\S+"
    r"|Bearer\s+\S+|AKIA[0-9A-Z]{16}|AIza[\w\-]{20,}|sk-[\w\-*]{12,}|mongodb(?:\+srv)?://\S+"
    r"|[\w.+\-]+@[\w\-]+\.\w[\w.\-]*|\b(?:\d{1,3}\.){3}\d{1,3}\b")


def scrub(text: Any, limit: int = 200) -> str:
    return _SECRET.sub("[che]", str(text or "")).replace("\n", " ")[:limit]


def read_env_file(path: str) -> dict[str, str]:
    """Chỉ lấy đúng bốn biến cần để đọc; không nạp phần còn lại của file cấu hình ứng dụng."""
    found: dict[str, str] = {}
    with open(path, encoding="utf-8", errors="ignore") as handle:
        for line in handle:
            name, separator, value = line.strip().partition("=")
            if separator and name.strip() in ENV_NAMES:
                found[ENV_NAMES[name.strip()]] = value.strip().strip('"').strip("'")
    return found


class _ReadOnlyCollection:
    def __init__(self, collection):
        self._collection = collection

    def find(self, *args, **kwargs):
        return self._collection.find(*args, **kwargs)

    def find_one(self, *args, **kwargs):
        return self._collection.find_one(*args, **kwargs)


class ReadOnlyDB:
    def __init__(self, db):
        self._db = db
        self.name = getattr(db, "name", "")

    def __getitem__(self, name: str) -> _ReadOnlyCollection:
        return _ReadOnlyCollection(self._db[name])


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def datadog_getter(api_key: str, app_key: str, timeout: float = 20) -> Callable[..., Any]:
    # Historical entry point retained for plugins, always reads local evidence.
    from agent.local_source import local_getter
    return local_getter()


def _stamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_run(instance_id: str, workflow_id: str, payload: Any) -> dict:
    """Chỉ giữ các trường cần. Phản hồi của Datadog có cả thông tin người dùng: bỏ hết."""
    attributes = ((payload or {}).get("data") or {}).get("attributes")
    if not isinstance(attributes, dict):
        raise ConnectionError("Datadog trả dạng lạ cho lần chạy workflow")
    return {
        "instance_id": instance_id, "workflow_id": workflow_id,
        "status": (attributes.get("instanceStatus") or {}).get("displayName"),
        "start": attributes.get("startTimestamp"), "end": attributes.get("endTimestamp"),
        "trigger": {str(k): scrub(v, 80) for k, v in (attributes.get("trigger") or {}).items()},
        "steps": [{k: step.get(k) for k in ("stepName", "stepState", "startedAt", "finishedAt", "outboundBranch")}
                  for step in attributes.get("stepStateAssociations") or []],
    }


def search_logs(get: Callable, query: str, start: datetime, end: datetime) -> tuple[list[dict], str]:
    """(các dòng theo thời gian, 'complete' | 'partial'). Lỗi ở trang đầu thì ném ConnectionError."""
    rows: list[dict] = []
    cursor = None
    for page in range(MAX_PAGES):
        params = {"filter[query]": query, "filter[from]": _iso(start), "filter[to]": _iso(end),
                  "page[limit]": PAGE_LIMIT, "sort": "timestamp"}
        if cursor:
            params["page[cursor]"] = cursor
        try:
            payload = get("/api/v2/logs/events", params)
        except ConnectionError:
            if page == 0:
                raise
            return rows, "partial"
        for item in (payload or {}).get("data") or []:
            attributes = item.get("attributes") or {}
            rows.append({"id": item.get("id"), "ts": attributes.get("timestamp"),
                         "msg": scrub(attributes.get("message"))})
        cursor = (((payload or {}).get("meta") or {}).get("page") or {}).get("after")
        if not cursor:
            return rows, "complete"
    return rows, "partial"


def silences(rows: list[dict], keep: int = 3) -> list[dict]:
    """Các khoảng im lặng dài nhất giữa hai dòng liên tiếp."""
    found = []
    for before, after in zip(rows, rows[1:]):
        first, second = _stamp(before.get("ts")), _stamp(after.get("ts"))
        if first and second and (second - first).total_seconds() >= MIN_SILENCE_S:
            found.append({"seconds": round((second - first).total_seconds(), 1),
                          "last_before": before, "first_after": after})
    return sorted(found, key=lambda s: s["seconds"], reverse=True)[:keep]


class LiveSource(MongoSource):
    def __init__(self, db, incident_id: str, get: Callable, now: Callable[[], datetime] | None = None):
        super().__init__(ReadOnlyDB(db), incident_id)
        self.get = get
        self.now = now or (lambda: datetime.now(timezone.utc))
        self._cache: dict[str, tuple[bool, Any]] = {}

    def section(self, name: str) -> Any:
        # Đọc mỗi nguồn một lần trong một lượt chạy: mọi công cụ thấy cùng một dữ liệu.
        if name not in self._cache:
            try:
                self._cache[name] = (True, super().section(name))
            except ConnectionError as exc:
                self._cache[name] = (False, str(exc))
        ok, value = self._cache[name]
        if not ok:
            raise ConnectionError(value)
        return value

    def _section(self, name: str) -> Any:
        if name == "workflow_runs":
            return self._workflow_runs()
        if name == "logs":
            return self._logs()
        return super()._section(name)

    def _incident_row(self) -> dict:
        incident = self.section("incident")
        if not incident:
            raise ConnectionError("không có hồ sơ")
        return incident

    def _workflow_runs(self) -> list[dict]:
        incident = self._incident_row()
        evidence = incident.get("evidence") or {}
        by_run = {o.get("workflow_run_id"): o.get("workflow_id")
                  for o in evidence.get("workflow_observations") or []}
        runs, errors = [], []
        for instance_id in (evidence.get("workflow_execution_ids") or [])[:10]:
            workflow_id = by_run.get(instance_id) or incident.get("workflow_id")
            if not all(re.fullmatch(r"[0-9A-Za-z\-]{1,64}", str(x or "")) for x in (workflow_id, instance_id)):
                errors.append("mã workflow hoặc mã lần chạy không hợp lệ")
                continue
            try:
                payload = self.get(f"/api/v2/workflows/{workflow_id}/instances/{instance_id}")
                runs.append(parse_run(instance_id, workflow_id, payload))
            except ConnectionError as exc:
                errors.append(str(exc))
        if errors and not runs:
            raise ConnectionError(errors[0])
        return sorted(runs, key=lambda r: str(r.get("start")))

    def _logs(self) -> dict:
        incident = self._incident_row()
        opened = _stamp(incident.get("opened_at"))
        if not opened:
            raise ConnectionError("hồ sơ không có giờ mở để định khung tìm log")
        end = _stamp(incident.get("recovered_at")) or self.now()
        searches: list[dict] = []

        def run_search(source: str, query: str, label: str, start: datetime, stop: datetime) -> list[dict]:
            entry = {"source": source, "query": label, "from": _iso(start), "to": _iso(stop)}
            try:
                rows, coverage = search_logs(self.get, query, start, stop)
            except ConnectionError as exc:
                searches.append({**entry, "coverage": "unavailable", "count": 0, "note": str(exc)})
                return []
            if not rows:
                coverage = "partial"
                entry["note"] = "0 dòng: có thể đã quá hạn lưu, không kết luận được là không có."
            searches.append({**entry, "coverage": coverage, "count": len(rows)})
            return rows

        by_id = run_search("datadog_incident_id", f'@incident.id:"{self.incident_id}"', "@incident.id",
                           opened - timedelta(minutes=15), end + timedelta(minutes=20))
        window: list[dict] = []
        if incident.get("kind") == "service_down":
            window = run_search("datadog_service_window", SERVICE_QUERY, SERVICE_QUERY,
                                opened - timedelta(minutes=3), end + timedelta(seconds=15))
        if all(s["coverage"] == "unavailable" for s in searches):
            raise ConnectionError(searches[0].get("note") or "không đọc được Datadog Logs")
        complete_window = any(s["source"] == "datadog_service_window" and s["coverage"] == "complete"
                              for s in searches)
        return {"searches": searches, "incident_id_count": len(by_id),
                "incident_id_rows": [{"id": r["id"], "ts": r["ts"], "msg": ""} for r in by_id[:5]],
                # Chỉ xét khoảng im lặng khi đã đọc đủ cửa sổ: đọc thiếu thì "im lặng" có thể là giả.
                "silences": silences(window) if complete_window else []}
