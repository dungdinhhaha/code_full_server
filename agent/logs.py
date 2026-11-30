"""Tìm bằng chứng trong nhật ký. Chỉ phân tích kết quả tìm kiếm đã có; không ghi gì.

Nội dung log là DỮ LIỆU không tin cậy. Mức khớp do mã xếp:
- exact: log mang đúng mã sự cố.
- probable: đúng dịch vụ và khung giờ nhưng không có mã, cần người xác nhận.
Trùng thời gian KHÔNG chứng minh quan hệ nhân quả.
"""
from __future__ import annotations

STARTUP = ("tracing initialized", "Background Scheduler", "LLM Observability enabled", "Application startup")
MIN_SILENCE_S = 60
LOOKBACK_S = 600
AFTER_COMMAND_S = 30


def _is_startup(message: str) -> bool:
    return any(mark.lower() in str(message).lower() for mark in STARTUP)


def analyze(incident: dict, logs: dict, runs: list[dict] | None, parse_time, local_text) -> dict:
    searched = [{k: s.get(k) for k in ("source", "query", "from", "to", "coverage", "count", "note")}
                for s in logs.get("searches", [])]
    complete = {s["source"] for s in searched if s["coverage"] == "complete"}
    findings: list[dict] = []
    opened = parse_time(incident.get("opened_at"))

    by_id = logs.get("incident_id_rows") or []
    if by_id or logs.get("incident_id_count"):
        findings.append({"kind": "logs_with_incident_id", "match_level": "exact",
                         "count": logs.get("incident_id_count", len(by_id)),
                         "log_ids": [r.get("id") for r in by_id][:5]})

    if incident.get("kind") == "service_down":
        window = next((s for s in searched if s["source"] == "datadog_service_window"), None)
        if window and window["coverage"] == "complete":
            findings.append({"kind": "service_logs_in_window", "match_level": "probable",
                             "count": window["count"], "from": window["from"], "to": window["to"]})
        for silence in logs.get("silences", []):
            last, first = silence.get("last_before") or {}, silence.get("first_after") or {}
            start, back = parse_time(last.get("ts")), parse_time(first.get("ts"))
            if not (start and back and opened):
                continue
            # Im lặng phải bắt đầu trước lúc mở hồ sơ, đủ dài, và kết thúc bằng dòng khởi động.
            if not (0 <= (opened - start).total_seconds() <= LOOKBACK_S and back > opened
                    and (back - start).total_seconds() >= MIN_SILENCE_S and _is_startup(first.get("msg"))):
                continue
            findings.append({"kind": "fault_start_window", "match_level": "probable",
                             "silence_s": round((back - start).total_seconds(), 1),
                             "last_log_local": local_text(start), "opened_local": local_text(opened),
                             "restart_log_local": local_text(back),
                             "log_ids": [last.get("id"), first.get("id")]})
            for run in runs or []:
                for step in run.get("steps", []):
                    sent = parse_time(step.get("startedAt"))
                    if step.get("stepName") == "Send_command" and sent \
                            and 0 <= (back - sent).total_seconds() <= AFTER_COMMAND_S:
                        findings.append({"kind": "restart_log_after_command", "match_level": "probable",
                                         "seconds_after_step_start": round((back - sent).total_seconds(), 1),
                                         "instance_id": run.get("instance_id"),
                                         "note": "trung thoi gian; chua chung minh lenh gay ra khoi dong"})
    return {"searched": searched, "complete_sources": sorted(complete), "findings": findings}
