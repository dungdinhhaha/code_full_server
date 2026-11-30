"""Dựng dữ liệu cho MỘT hồ sơ bất kỳ, đọc trực tiếp MongoDB và Datadog, chỉ đọc và đã che.

Trả cùng dạng với dữ liệu đã chụp (original, logs, service_logs, workflow_runs, records) để AI agent tìm
được, kèm danh sách mục còn thiếu do luật trong `tools` lập. Nguồn nào đọc lỗi thì ghi vào `unavailable`,
không bao giờ coi là "không có".
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from agent import live_source
from agent.live_source import ReadOnlyDB, parse_run, scrub
from agent.mongo_store import INCIDENT_FIELDS, plain
from agent.tools import Toolbox

# Ca không gửi lệnh tới thiết bị: không hỏi "kết quả lệnh", trừ khi workflow có chạy bước gửi lệnh.
NO_ACK_KINDS = frozenset({"false_offline", "service_down", "soil_humidity_spike", "soil_humidity_out_of_range",
                          "dependency_degraded", "detector_heartbeat_missing", "ai_provider_failure"})
OPEN_SPAN = timedelta(minutes=60)    # hồ sơ chưa ghi phục hồi: chỉ xét một giờ đầu
RUN_PAD = timedelta(minutes=15)
MAX_RUN_DETAILS = 12
LOG_PAGES = 3
SERVICE_QUERY = "service:smiot-smart-farm"
_KEEP = re.compile(r"(?i)(workflow|command|trace|lot|zone|event|execution|status|farm|node|incident|kind|action|"
                   r"decision|state|valid|source|created_at|acknowledged_at|verified_at|published_at|opened_at|"
                   r"observed_at|captured_at|timestamp|^ts$|value|soil|run_id|scenario)")
_DROP = re.compile(r"(?i)(message|text|user|email|actor|token|secret|key$|url|payload|snapshot|raw)")


def stamp(value: Any) -> datetime | None:
    return live_source._stamp(value)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def flat(document: dict, prefix: str = "", out: dict | None = None, depth: int = 0) -> dict:
    """Chỉ giữ trường cần cho việc tìm bằng chứng; mọi chuỗi đều được che."""
    out = {} if out is None else out
    for name, value in document.items():
        key = prefix + str(name)
        if isinstance(value, dict) and depth < 3:
            flat(value, key + ".", out, depth + 1)
        elif isinstance(value, (str, int, float, bool, datetime)) or (name == "_id" and value is not None):
            if (key == "_id" or _KEEP.search(key)) and not _DROP.search(key):
                if isinstance(value, datetime):
                    out[key] = plain(value)
                else:
                    out[key] = value if isinstance(value, (int, float, bool)) else scrub(value, 160)
    return out


def fetch_logs(get: Callable, query: str, start: datetime, end: datetime) -> tuple[list[dict], str]:
    rows: list[dict] = []
    cursor = None
    for page in range(LOG_PAGES):
        params = {"filter[query]": query, "filter[from]": iso(start), "filter[to]": iso(end),
                  "page[limit]": 1000, "sort": "timestamp"}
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
            extra = dict(attributes.get("attributes") or {})
            if attributes.get("trace_id"):
                extra["trace_id"] = attributes["trace_id"]
            row = {"ts": attributes.get("timestamp"), "msg": scrub(attributes.get("message"), 160)}
            if kept := flat(extra):
                row["attr"] = kept
            rows.append(row)
        cursor = (((payload or {}).get("meta") or {}).get("page") or {}).get("after")
        if not cursor:
            # 0 dòng: log có thể đã quá hạn lưu, không kết luận được là không có.
            return rows, "complete" if rows else "partial"
    return rows, "partial"


def _runs(get: Callable, incident: dict, opened: datetime, end: datetime) -> list[dict]:
    """Lần chạy ghi trong hồ sơ, cộng các lần chạy của cùng workflow quanh thời gian sự cố."""
    if getattr(get, "local", False):
        # External workflow IDs on historical records are not local run proof.
        return []
    evidence = incident.get("evidence") or {}
    by_run = {o.get("workflow_run_id"): o.get("workflow_id") for o in evidence.get("workflow_observations") or []}
    default = str(incident.get("workflow_id") or "")
    wanted: dict[str, str] = {str(i): str(by_run.get(i) or default)
                              for i in (evidence.get("workflow_execution_ids") or [])[:MAX_RUN_DETAILS]}
    errors: list[str] = []
    if re.fullmatch(r"[0-9A-Za-z\-]{1,64}", default):
        try:
            listed = get(f"/api/v2/workflows/{default}/instances", {"page[size]": 100})
        except ConnectionError as exc:
            errors.append(str(exc))
        else:
            for item in (listed or {}).get("data") or []:
                attributes = item.get("attributes") or item
                identifier = str(item.get("id") or attributes.get("id") or "")
                started = stamp(attributes.get("startTimestamp"))
                if identifier and started and opened - RUN_PAD <= started <= end + RUN_PAD:
                    wanted.setdefault(identifier, default)
    runs = []
    for identifier, workflow_id in list(wanted.items())[:MAX_RUN_DETAILS]:
        if not all(re.fullmatch(r"[0-9A-Za-z\-]{1,64}", x or "") for x in (identifier, workflow_id)):
            continue
        try:
            runs.append(parse_run(identifier, workflow_id,
                                  get(f"/api/v2/workflows/{workflow_id}/instances/{identifier}")))
        except ConnectionError as exc:
            errors.append(str(exc))
    if errors and not runs:
        raise ConnectionError(errors[0])
    return sorted(runs, key=lambda r: str(r.get("start")))


def _gap_impact(db, opened: datetime, end: datetime) -> dict | None:
    """Sự cố dừng dịch vụ: đo khoảng không có mẫu cảm biến, so với 8 phút trước đó."""
    def times(start: datetime, stop: datetime) -> list[datetime]:
        rows = db["telemetry"].find({"timestamp": {"$gte": start, "$lt": stop}},
                                    {"timestamp": 1, "_id": 0}).sort("timestamp", 1).limit(20000)
        return [stamp(plain(r["timestamp"])) for r in rows]

    def widest(values: list[datetime]) -> tuple[float, datetime | None, datetime | None]:
        gaps = [((b - a).total_seconds(), a, b) for a, b in zip(values, values[1:])]
        return max(gaps, key=lambda g: g[0]) if gaps else (0.0, None, None)

    inside = times(opened - timedelta(minutes=5), min(end, opened + timedelta(minutes=30)) + timedelta(minutes=3))
    before = times(opened - timedelta(minutes=13), opened - timedelta(minutes=5))
    gap, first, last = widest(inside)
    usual = widest(before)[0]
    if not usual or gap < 60 or gap < 3 * usual:
        return None
    local = timezone(timedelta(hours=7))
    return {"label": "gián đoạn mẫu trong MongoDB",
            "detail": f"Database không ghi nhận mẫu cảm biến nào từ {first.astimezone(local):%H:%M:%S} đến "
                      f"{last.astimezone(local):%H:%M:%S} ngày {first.astimezone(local):%d/%m} "
                      f"({str(round(gap, 1)).replace('.', ',')} giây). Trước đó khoảng trống lớn nhất là "
                      f"{str(round(usual, 1)).replace('.', ',')} giây. Đây là khoảng trống quan sát được; "
                      "cần đối soát sequence để kết luận có mẫu bị mất vĩnh viễn hay không."}


class _Source:
    """Cùng giao diện `section` như nguồn file, trên dữ liệu vừa đọc."""

    def __init__(self, data: dict, down: set[str]):
        self.data, self.down = data, down

    def section(self, name: str) -> Any:
        if name in self.down:
            raise ConnectionError(f"{name} unavailable")
        return self.data.get(name)


def build(database, incident_id: str, get: Callable, now: datetime | None = None) -> tuple[dict, dict]:
    """Trả (case cho AI agent, báo cáo gồm missing_evidence). Ném KeyError nếu không có hồ sơ."""
    db = ReadOnlyDB(database)
    row = db["operational_incidents"].find_one({"_id": incident_id}, {k: 1 for k in (*INCIDENT_FIELDS, "opened_by")})
    if row is None:
        raise KeyError("khong co ho so")
    incident = plain(row)
    incident["evidence"] = incident.get("evidence") or {}
    opened = stamp(incident.get("opened_at") or incident.get("detected_at"))
    if opened is None:
        raise KeyError("ho so khong co gio mo")
    now = now or datetime.now(timezone.utc)
    recovered = stamp(incident.get("recovered_at"))
    end = recovered or min(now, opened + OPEN_SPAN)
    unavailable: set[str] = set()

    def guard(name: str, action: Callable, fallback: Any) -> Any:
        try:
            return action()
        except Exception:  # nguồn đọc lỗi: ghi lại, không coi là rỗng
            unavailable.add(name)
            return fallback

    def rows_of(collection: str, query: dict, limit: int = 100) -> list[dict]:
        return [flat(r) for r in db[collection].find(query).limit(limit)]

    records = {name: guard(name, lambda n=name: rows_of(n, {"incident_id": incident_id}), [])
               for name in ("action_ledger", "operational_decisions", "notifications", "incident_telemetry_evidence")}
    farm, node = incident.get("farm_key"), incident.get("node_id")
    on_farm = farm not in (None, "", "_system")
    if on_farm:
        records["lot_sensor_assignments"] = guard("lot_sensor_assignments", lambda: rows_of(
            "lot_sensor_assignments", {"farm_key": farm}, 60), [])

        def telemetry() -> list[dict]:
            found = db["telemetry"].find(
                {"meta.farm_key": farm, "meta.node_id": node, "meta.measurement_type": "node",
                 "timestamp": {"$gte": opened - timedelta(minutes=5),
                               "$lte": min(end, opened + OPEN_SPAN) + timedelta(minutes=5)}},
                {"timestamp": 1, "readings.soil_hum": 1, "_id": 0}).sort("timestamp", 1).limit(800)
            return [{"ts": plain(r["timestamp"]), "soil_hum": (r.get("readings") or {}).get("soil_hum")}
                    for r in found]

        records["telemetry"] = guard("telemetry", telemetry, [])

    tagged: list[dict] = []
    searches: list[dict] = []
    try:
        tagged, coverage = fetch_logs(get, f'@incident.id:"{incident_id}"', opened - RUN_PAD,
                                      end + timedelta(minutes=20))
        searches.append({"source": "datadog_incident_id", "query": "@incident.id", "from": iso(opened - RUN_PAD),
                         "to": iso(end + timedelta(minutes=20)), "coverage": coverage, "count": len(tagged)})
    except ConnectionError:
        unavailable.add("logs")
    window: list[dict] = []
    window_coverage = "unavailable"
    service = incident.get("kind") == "service_down"
    start_window = opened - timedelta(minutes=5)
    stop_window = min(end + timedelta(seconds=30), opened + timedelta(minutes=10))
    try:
        window, window_coverage = fetch_logs(get, SERVICE_QUERY, start_window, stop_window)
        if service:
            searches.append({"source": "datadog_service_window", "query": SERVICE_QUERY, "from": iso(start_window),
                             "to": iso(stop_window), "coverage": window_coverage, "count": len(window)})
    except ConnectionError:
        unavailable.add("service_logs")
    runs = guard("workflow_runs", lambda: _runs(get, incident, opened, end), [])

    silence_rows = [{"id": None, "ts": r["ts"], "msg": r["msg"]} for r in window]
    log_section = {"searches": searches, "incident_id_count": len(tagged), "incident_id_rows": [],
                   "silences": live_source.silences(silence_rows) if window_coverage == "complete" else []}
    commands = (incident["evidence"].get("action_command_ids") or [])
    candidates = [{"collection": "operational_decisions", "command_id": d.get("_id"),
                   "incident_id": d.get("incident_id"), "farm_key": incident.get("farm_key"),
                   "node_id": incident.get("node_id"), "at": d.get("created_at")}
                  for d in records["operational_decisions"] if d.get("_id") in commands]
    source = _Source({"incident": incident, "workflow_runs": runs, "action_ledger": records["action_ledger"],
                      "command_candidates": candidates, "evidence_links": [], "logs": log_section},
                     {name for name in ("workflow_runs", "action_ledger") if name in unavailable}
                     | ({"logs"} if "logs" in unavailable else set()))
    answer = Toolbox(source, incident_id).call("find_missing_evidence", {})
    if answer["status"] != "ok":
        raise ConnectionError("khong lap duoc danh sach bang chung con thieu")
    missing = answer["data"]["missing"]
    sent = any("Send_command" in [s.get("stepName") for s in r.get("steps") or []] for r in runs)
    if incident.get("kind") in NO_ACK_KINDS and not sent:
        missing = [m for m in missing if m["item"] != "command_record"]
    impact = guard("impact", lambda: _gap_impact(db, opened, end), None) if service else None
    if not on_farm:  # sự cố cấp dịch vụ: không gắn lô
        missing = [m for m in missing if m["item"] != "lot_impact"]

    original = {k: incident.get(k) for k in ("_id", "kind", "status", "farm_key", "node_id", "synthetic", "opened_by",
                                             "opened_at", "monitor_id", "workflow_id", "lot_id", "zone_id")}
    original["opened_at"] = incident.get("opened_at") or incident.get("detected_at")
    original["recovered_at"] = iso(end)  # mốc cuối khung tìm
    original["recorded_recovery"] = incident.get("recovered_at")
    original["evidence"] = {k: [str(i) for i in incident["evidence"].get(k) or []]
                            for k in ("workflow_execution_ids", "trace_ids", "action_command_ids")}
    steps_runs = [{**r, "trigger": {k: v for k, v in (r.get("trigger") or {}).items() if v not in ("", None)},
                   "steps": [s.get("stepName") for s in r.get("steps") or []]} for r in runs]
    case = {"original": original, "logs": {"coverage": searches[0]["coverage"] if searches else "unavailable",
                                           "rows": tagged},
            "workflow_runs": steps_runs, "records": records, "impact": impact,
            "blank_incident_runs": sorted(r["instance_id"] for r in runs
                                          if (r.get("trigger") or {}).get("incident_id", None) == ""),
            "unavailable": sorted(unavailable)}
    if window:
        case["service_logs"] = {"coverage": window_coverage, "rows": window}
    return case, {"missing_evidence": missing}
