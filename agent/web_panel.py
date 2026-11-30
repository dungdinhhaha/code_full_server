"""Khối giao diện "Agent điều tra". Chỉ vẽ lại báo cáo đã qua bộ kiểm chứng; không gọi model, không ghi gì.

Gọi `render_agent_panel(report, source_text, events, table)` ngay sau pha "Phản ứng" của trang sự cố.
Mọi câu chữ ở đây lấy số liệu từ báo cáo; mã nội bộ được đổi sang tiếng Việt.
"""
from __future__ import annotations

from nicegui import ui

from agent.summary import MISSING_VI
from agent.tools import parse_time
from agent.summary import local_text
from components.ui_kit import phase_block, source_note, stat, stats, status_chip

PANEL_CSS = """
.ag-sum { display:grid; grid-template-columns:90px minmax(0,1fr); gap:8px 14px; width:100%; }
.ag-k { font-size:12px; font-weight:600; color:var(--sm-ink-3); padding-top:1px; }
.ag-v { font-size:13px; line-height:1.55; color:var(--sm-ink); }
@media (max-width:640px) { .ag-sum { grid-template-columns:minmax(0,1fr); gap:2px; } .ag-v { margin-bottom:8px; } }
"""

LEVEL_VI = {
    "exact": ("info", "Khớp chính xác"), "probable": ("watch", "Có ứng viên, cần người xem"),
    "ambiguous": ("watch", "Khớp mơ hồ"), "not_found": ("act", "Đã tìm, không thấy"),
    "not_searched": ("stale", "Chưa tìm"), "unavailable": ("stale", "Không đọc được"),
}
SOURCE_VI = {
    "datadog_incident_id": "Nhật ký SMIOT, tìm theo mã sự cố",
    "datadog_service_window": "Nhật ký SMIOT, tìm theo dịch vụ và khung giờ",
    "server_journal": "Nhật ký trên máy chủ",
}
COVERAGE_VI = {"complete": "Tìm hết", "partial": "Mới một phần", "expired": "Đã quá hạn lưu",
               "unavailable": "Không đọc được"}
TOOL_VI = {
    "get_incident": "Đọc hồ sơ sự cố", "check_recovery_evidence": "Kiểm bằng chứng phục hồi",
    "get_workflow_runs": "Đọc các lần chạy workflow", "get_workflow_run_detail": "Đọc chi tiết một lần chạy",
    "get_command_ledger": "Đọc sổ lệnh", "find_missing_evidence": "Tìm bằng chứng còn thiếu",
    "get_bits_result": "Đọc kết quả Bits AI", "search_logs": "Tìm trong nhật ký",
    "list_required_evidence": "Xem danh sách bằng chứng cần có", "reconcile_commands": "Đối chiếu lệnh",
    "check_farm_recovery": "Kiểm số đo nhà màng", "find_data_gaps": "Tìm khoảng thiếu mẫu",
    "compute_lot_impact": "Tính ảnh hưởng tới lô", "find_similar_incidents": "Tìm sự cố tương tự",
    "get_lessons": "Đọc bài học đã duyệt",
}
STATUS_VI = {"ok": "Có dữ liệu", "empty": "Không có bản ghi", "unavailable": "Không đọc được", "denied": "Bị chặn"}


RESULT_VI = {"already_healthy": "đã khoẻ sẵn", "recovered": "đã phục hồi"}


def _vietnamese(text: str) -> str:
    """Đổi mã kết quả của workflow sang tiếng Việt khi hiển thị (bản ghi gốc giữ nguyên)."""
    for code, word in RESULT_VI.items():
        text = text.replace(code, f"“{word}”")
    for code in ("get_workflow_runs", "search_logs", "get_command_ledger"):
        text = text.replace(code, TOOL_VI[code].lower())
    return text


def _when(value) -> str:
    stamp = parse_time(value)
    return local_text(stamp) if stamp else str(value or "không rõ giờ")


def _number(value) -> str:
    return str(value).replace(".", ",")


def _explain(item: dict, report: dict) -> str:
    """Câu giải thích tiếng Việt cho một mục thiếu, ghép từ số liệu có cấu trúc trong báo cáo."""
    search = report.get("log_search") or {}
    findings = {f["kind"]: f for f in search.get("findings", [])}
    key, level = item["item"], item["match_level"]
    if key == "fault_started_at" and level == "probable" and "fault_start_window" in findings:
        f = findings["fault_start_window"]
        return (f"App ghi dòng cuối lúc {f['last_log_local']}, im lặng {_number(f['silence_s'])} giây, "
                f"rồi ghi dòng khởi động lúc {f['restart_log_local']}. Hồ sơ mở lúc {f['opened_local']}. "
                "Đây là ứng viên, chưa phải mốc đã xác nhận.")
    if key == "application_logs" and "service_logs_in_window" in findings:
        f = findings["service_logs_in_window"]
        return (f"Hồ sơ chưa gắn nhật ký ứng dụng. Datadog có {f['count']} dòng của dịch vụ trong khung giờ "
                "nhưng các dòng này không mang mã sự cố.")
    if key == "command_record" and item.get("candidates"):
        steps = ", ".join(_when(c.get("at")) for c in item["candidates"])
        return (f"Sổ lệnh trống. Workflow có bước gửi lệnh đã chạy lúc {steps}. "
                "Mới chứng minh bước đã chạy, chưa xem nội dung và kết quả lệnh trên máy.")
    if key == "command_id_not_in_ledger" and item.get("candidates"):
        return ("Một mã lệnh trong hồ sơ không có trong sổ lệnh. Tìm thấy ở bản ghi quyết định vận hành; "
                "đó là quyết định, không phải lệnh gửi tới thiết bị.")
    if level == "not_searched":
        return "Hồ sơ không ghi mục này. Agent chưa tìm đủ ở nguồn khác, nên chưa kết luận là không có."
    if level == "unavailable":
        return "Không đọc được nguồn chứa mục này."
    if level == "not_found":
        return "Đã tìm hết khung giờ của nguồn này và không thấy."
    return "Có ứng viên cần người xem lại."


def _plain_table(headers: list[str], rows: list[list], min_width: int = 520) -> None:
    with ui.element("div").classes("sm-scroll-x sm-stack-table").style("width:100%"):
        with ui.element("table").classes("sm-table").style(f"min-width:{min_width}px;width:100%"):
            with ui.element("thead"), ui.element("tr"):
                for header in headers:
                    with ui.element("th"):
                        ui.label(header)
            with ui.element("tbody"):
                for row in rows:
                    with ui.element("tr"):
                        for header, cell in zip(headers, row):
                            with ui.element("td").props(f'data-label="{header}"'):
                                cell() if callable(cell) else ui.label(str(cell))


def _title(text: str) -> None:
    ui.label(text).classes("inc-block-title").style("margin:4px 0 -4px")


def _tool_results(events: list[dict] | None) -> list[dict]:
    found = []
    for event in events or []:
        if event["kind"] in ("prefetch_result", "tool_result", "harness_check"):
            body = event["payload"]
            found.append(body["result"] if event["kind"] == "prefetch_result" else body)
    return found


def _service_basis(results: list[dict]) -> str:
    """Căn cứ của kết luận phục hồi, đọc từ bằng chứng của lượt chạy."""
    for result in results:
        if result["tool"] == "check_recovery_evidence" and result["status"] == "ok":
            data = result["data"]
            basis = (f"HTTP {data['http_status']}" if "http_status" in data
                     else f"bộ giám sát {data.get('monitor_state')}, {data.get('fresh_normal_samples')} mẫu bình thường")
            return f"{basis} · mẫu mới nhất cách {_number(data.get('newest_sample_age_s'))} giây"
    return "chưa có bản kiểm"


def render_agent_start(on_find, on_replay=None, number: int = 4) -> None:
    """Pha agent khi chưa chạy: nói agent sẽ làm gì và đưa nút để người dùng cho chạy.
    `on_replay` chỉ có khi có sẵn bản ghi lượt chạy bằng model."""
    with phase_block(number, "Agent kiểm chứng", "mixed", note="chỉ đọc · không điều khiển, không đóng sự cố",
                     has_evidence=False):
        ui.label("Agent chưa chạy. Bấm nút để agent kiểm hồ sơ còn thiếu bằng chứng nào, rồi tìm manh mối trong "
                 "nhật ký, các lần chạy workflow và sổ lệnh. Agent không tự gắn gì vào hồ sơ.").classes("sm-note")
        with ui.element("div").style("display:flex;gap:8px;flex-wrap:wrap"):
            ui.button("Đi tìm bằng chứng còn thiếu", icon="search", on_click=on_find).props(
                "unelevated no-caps").classes("sm-btn")
            if on_replay:
                ui.button("Xem lượt GPT đã ghi", on_click=on_replay).props("flat no-caps").classes("sm-btn-quiet")


def render_agent_panel(report: dict, source_text: str, events: list[dict] | None = None, table=None,
                       number: int = 4, extra=None) -> None:
    """Vẽ phần agent như một pha của hồ sơ. `table`: hàm vẽ bảng của trang sự cố, để cùng kiểu.
    `extra(table)`: phần vẽ thêm bên trong cùng khung pha."""
    table = table or _plain_table
    summary, conclusions = report["summary"], report["conclusions"]
    search = report.get("log_search") or {}
    missing = report["missing_evidence"]
    with_candidates = sum(1 for m in missing if m["match_level"] in ("exact", "probable"))
    recovered = conclusions["service"] == "da_phuc_hoi"
    enough = conclusions["operations"] == "du_bang_chung"
    results = _tool_results(events)

    with phase_block(number, "Agent kiểm chứng", "mixed", note="chỉ đọc · không điều khiển, không đóng sự cố"):
        with stats():
            stat("Dịch vụ / thiết bị", "Đã phục hồi" if recovered else "Cần xác minh",
                 meta=_service_basis(results), level=None if recovered else "watch")
            stat("Vận hành nhà màng", "Đủ bằng chứng" if enough else "Chưa đủ bằng chứng",
                 meta="lý do ghi ở dòng Kết quả bên dưới", level=None if enough else "watch")
            stat("Bằng chứng còn thiếu", len(missing), meta=f"{with_candidates} mục agent tìm được ứng viên")
            if search:
                parts = [f"{s['count']} {'theo mã sự cố' if s['source'] == 'datadog_incident_id' else 'theo dịch vụ'}"
                         for s in search["searched"] if s["source"].startswith("datadog_")]
                stat("Dòng log đã tìm", max((s.get("count") or 0 for s in search["searched"]), default=0),
                     meta="Datadog, bản đã lưu: " + ", ".join(parts))

        _title("Tóm tắt 3 dòng")
        with ui.element("div").classes("inc-card ag-sum"):
            for key, label in (("su_viec", "Sự việc"), ("ket_qua", "Kết quả"), ("con_thieu", "Còn thiếu")):
                ui.label(label).classes("ag-k")
                ui.label(_vietnamese(summary[key])).classes("ag-v")

        for w in (w for w in report.get("warnings", []) if w["code"] == "run_after_recovered"):
            with ui.element("div").classes("sm-banner"):
                ui.label(f"Một lần chạy workflow bắt đầu {w['seconds']} giây sau khi hồ sơ ghi phục hồi và có bước "
                         f"gửi lệnh. Hồ sơ ghi kết quả: {_vietnamese(w.get('recorded_status') or 'không ghi')}.")

        _title("Bằng chứng còn thiếu và agent tìm được gì")
        rows = []
        for item in missing:
            level, text = LEVEL_VI.get(item["match_level"], ("none", item["match_level"]))
            name = MISSING_VI.get(item["item"], item["item"])
            rows.append([name[:1].upper() + name[1:],
                         lambda level=level, text=text: status_chip(level, text),
                         _explain(item, report)])
        if rows:
            table(["Mục", "Tình trạng", "Agent tìm thấy"], rows, 640)
        else:
            ui.label("Không thấy mục thiếu trong danh sách kiểm tra.").classes("sm-note")

        with ui.element("div").style("width:100%"):
            if search:
                with ui.expansion("Đã tìm log ở đâu").classes("w-full"):
                    table(["Nguồn", "Mức phủ", "Số dòng"],
                          [[SOURCE_VI.get(s["source"], s["source"]), COVERAGE_VI.get(s["coverage"], s["coverage"]),
                            s["count"]] for s in search["searched"]], 420)
                    for f in (f for f in search["findings"] if f["kind"] == "restart_log_after_command"):
                        ui.label(f"Dòng khởi động xuất hiện {_number(f['seconds_after_step_start'])} giây sau khi bước "
                                 "gửi lệnh bắt đầu. Đây là trùng thời gian, chưa chứng minh lệnh gây ra khởi động."
                                 ).classes("sm-note")
            if report["accepted_claims"]:
                with ui.expansion(f"Các ý đã qua bộ kiểm chứng ({len(report['accepted_claims'])})").classes("w-full"):
                    table(["Ý", "Mã bằng chứng"],
                          [[_vietnamese(c["text"]), ", ".join(c["evidence"])] for c in report["accepted_claims"]], 520)
                    ui.label(f"Số ý bị chặn: {len(report['rejected_claims'])}. Bộ kiểm chứng kiểm nguồn và con số, "
                             "không chứng minh được ý nghĩa của câu.").classes("sm-note")
            if results:
                with ui.expansion(f"Agent đã làm gì ({len(results)} bước đọc dữ liệu)").classes("w-full"):
                    table(["Bước", "Kết quả", "Mã bằng chứng"],
                          [[TOOL_VI.get(r["tool"], r["tool"]), STATUS_VI.get(r["status"], r["status"]),
                            r["evidence_id"]] for r in results], 520)

        source_note(source_text)
        if extra:
            extra(table)
