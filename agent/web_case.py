"""Pha 4: còn thiếu gì, cho GPT đi tìm, người dùng DUYỆT để gắn vào hồ sơ. Phần giải thích nằm trong "Chi tiết"."""
from __future__ import annotations

import re
from typing import Callable

from nicegui import run, ui

from agent import approve, case_hunt, recover_agent
from agent.summary import MISSING_VI
from components.ui_kit import phase_block, state_panel, status_chip

MODEL = "gpt-5.6-terra"
SOURCE_VI = {
    "workflow_runs_read": "Lịch sử workflow", "notifications": "Thông báo", "impact": "Khoảng thiếu số đo",
    "service_logs": "Log dịch vụ", "logs": "Log mang mã sự cố", "telemetry": "Số đo cảm biến",
    "workflow_runs": "Lịch sử workflow", "action_ledger": "Sổ lệnh", "operational_decisions": "Bản ghi quyết định",
    "lot_sensor_assignments": "Bảng gán lô", "incident_telemetry_evidence": "Số đo gắn sự cố",
}
CASE_CSS = """
.ag-row { display:flex; gap:10px; align-items:center; justify-content:space-between; flex-wrap:wrap; width:100%;
  border-top:1px solid var(--sm-net-soft); padding-top:8px; }
.ag-row > .ag-what { flex:1 1 260px; min-width:0; }
.ag-head { display:flex; gap:10px; align-items:center; justify-content:space-between; width:100%; }
"""


def _clip(text: object, limit: int = 70) -> str:
    word = " ".join(str(text or "").split())
    return word if len(word) <= limit else word[:limit - 1] + "…"


def _name(item: str) -> str:
    text = MISSING_VI.get(item, case_hunt.ITEMS.get(item, item))
    return text[:1].upper() + text[1:]


def brief(record: dict) -> str:
    """Một dòng ngắn, ghép từ chính bản ghi (không lấy lời của model)."""
    source, content = record.get("source"), str(record.get("content") or "")
    if source == "service_logs":
        gap = re.search(r"không ghi gì trong ([\d,]+) giây", str(record.get("code_note") or ""))
        if gap:
            return f"Dòng log cuối trước khi dịch vụ im {gap.group(1)} giây"
        found = [re.search(p, content) for p in (r"\[(smiot[\w.]*)\]", r'"event":\s*"(\w+)"', r'"farm":\s*"(\w+)"')]
        parts = [m.group(1).replace("smiot_", "") for m in found if m]
        return " · ".join(parts) if parts else content[:80]
    if source == "workflow_runs":
        match = re.match(r"Lần chạy (\w+)", content)
        return f"Lần chạy workflow {match.group(1) if match else ''} có bước gửi lệnh"
    return content[:90]


def _details(case: dict, items: list[str], out: dict | None) -> None:
    for item in items:
        ui.label(_name(item)).classes("sm-h2")
        for text in case_hunt.why_missing(case, item):
            ui.label("Vì sao thiếu: " + text).classes("sm-note")
        if not out:
            continue
        for row in out["accepted"].get(item) or []:
            ui.label(f"{row['at']} · {row['content']}").classes("sm-code")
            if row.get("code_note"):
                ui.label(row["code_note"]).classes("sm-note")
            if row.get("model_reason"):
                ui.label("AI agent giải thích (chưa kiểm chứng): " + row["model_reason"]).classes("sm-note")
    if out:
        ui.label(f"AI agent đã tra {len(out['steps'])} lượt").classes("sm-h2")
        for step in out["steps"]:
            ui.label(step).classes("sm-code")
        ui.label(f"Code loại {len(out['rejected'])} bản ghi. Token nhà cung cấp báo: {out['usage']['in']} gửi, "
                 f"{out['usage']['out']} nhận.").classes("sm-note")


def render_case_phase(case_name: str, report: dict, incident_id: str, search_with_gpt: Callable | None,
                      saved: dict, database: Callable, user: str, number: int = 4,
                      footnote: str = "", case: dict | None = None,
                      diagnose_cause: Callable | None = None, recovery_report: dict | None = None,
                      extra: Callable | None = None) -> None:
    """`search_with_gpt(case, items)`: chạy GPT; None nghĩa là chưa bật nên không gửi gì ra ngoài.
    `database()`: trả MongoDB để ghi liên kết bằng chứng. `saved`: kết quả GPT gần nhất theo ca."""
    case = case or case_hunt.load_case(case_name)  # có sẵn: dữ liệu vừa đọc trực tiếp
    items = [m["item"] for m in report["missing_evidence"] if m["item"] in case_hunt.ITEMS]
    impact = case.get("impact")
    if impact:  # ảnh hưởng đã đo được: không còn hỏi "lô bị ảnh hưởng"
        items = [i for i in items if i != "lot_impact"]

    with phase_block(number, "Agent điều tra", "mixed", note="agent chỉ đọc · người duyệt mới được gắn"):
        area = ui.element("div").classes("sm-stack").style("gap:10px;width:100%")

    def links() -> tuple[dict, str | None]:
        try:
            return approve.active_links(database(), incident_id), None
        except Exception as exc:
            return {}, f"Không kết nối được MongoDB ({type(exc).__name__}) nên chưa duyệt được."

    def act(action: Callable, done: str) -> None:
        try:
            action(database())
        except Exception as exc:
            ui.notify(f"Không ghi được MongoDB ({type(exc).__name__})", color="negative")
            return
        ui.notify(done, color="positive")
        draw()

    def candidate(item: str, record: dict, link: dict | None, writable: bool) -> None:
        with ui.element("div").classes("ag-row"):
            with ui.element("div").classes("ag-what"):
                ui.label(brief(record)).classes("ag-v")
                note = f"{record.get('at') or record.get('event_at') or ''} · " \
                       f"{SOURCE_VI.get(record.get('source'), record.get('source'))}"
                level = record.get("level") or record.get("match_level")
                if level == "co_kha_nang":
                    note += " · không mang mã sự cố"
                ui.label(note).classes("sm-note")
            if link:
                with ui.element("div").style("display:flex;gap:6px;align-items:center"):
                    status_chip("ok", f"Đã gắn · {link['approved_by']}")
                    ui.button("Gỡ", on_click=lambda k=link["source_id"]: act(
                        lambda db: approve.unlink(db, incident_id, k, user), "Đã gỡ khỏi hồ sơ")
                    ).props("flat dense no-caps").classes("sm-btn-quiet")
            elif writable:
                ui.button("Duyệt, gắn vào hồ sơ", on_click=lambda i=item, r=record: act(
                    lambda db: approve.approve(db, incident_id, i, r, user), "Đã gắn vào hồ sơ")
                ).props("unelevated dense no-caps").classes("sm-btn")

    def draw() -> None:
        area.clear()
        out = saved.get(case_name)
        attached, problem = links()
        done = {doc["item"] for doc in attached.values()}
        with area:
            if problem:
                ui.label(problem).classes("sm-banner")
            if impact:
                ui.label(f"Ảnh hưởng: {impact['label']}").classes("sm-banner")
            if case.get("unavailable"):
                ui.label("Không đọc được: " + ", ".join(SOURCE_VI.get(s, s) for s in case["unavailable"])
                         + ". Chưa kết luận được các mục phụ thuộc nguồn này.").classes("sm-banner")
            left = [i for i in items if i not in done]
            ui.label(f"Còn thiếu {len(left)}/{len(items)} bằng chứng" if items else "Không thiếu bằng chứng nào "
                     "trong danh sách kiểm tra.").classes("sm-h2")
            for item in items:
                mine = [d for d in attached.values() if d["item"] == item]
                found = (out or {}).get("accepted", {}).get(item) or []
                waiting = [r for r in found if approve.link_key(item, r) not in attached]
                with ui.element("div").classes("inc-card sm-stack").style("gap:8px;width:100%"):
                    with ui.element("div").classes("ag-head"):
                        ui.label(_name(item)).classes("sm-h2")
                        if mine:
                            status_chip("ok", "Đã bổ sung")
                        elif waiting:
                            status_chip("watch", "Chờ duyệt")
                        elif out:
                            status_chip("stale", "Chưa tìm thấy")
                        else:
                            status_chip("none", "Thiếu")
                    for doc in mine:
                        candidate(item, doc, doc, True)
                    for record in waiting:
                        candidate(item, record, None, problem is None)
            if out and out.get("error"):
                ui.label(f"AI agent chưa chạy xong ({out['error']}). Đây không phải kết luận là không có.").classes(
                    "sm-note")
            if items and search_with_gpt is not None:
                ui.button("Cho AI agent tìm lại" if out else "Cho AI agent đi tìm", icon="search", on_click=ask).props(
                    "unelevated no-caps").classes("sm-btn")
            elif items:
                ui.label("AI agent chưa được bật ở bản này.").classes("sm-note")
            if items:
                with ui.expansion("Chi tiết: vì sao thiếu, AI agent đã làm gì").classes("w-full"):
                    if impact:
                        ui.label("Ảnh hưởng").classes("sm-h2")
                        ui.label(impact["detail"]).classes("sm-note")
                    _details(case, items, out)
            if diagnose_cause is not None or recovery_report:
                ui.separator()
                ui.label("Chẩn đoán nguyên nhân").classes("sm-h2")
                if recovery_report:
                    ui.label("Nguồn: ảnh chụp trước khi SSM phục hồi, kết quả guard và kiểm tra MongoDB sau khi chạy. "
                             "AI chỉ giải thích; script có guard quyết định phục hồi.").classes("sm-note")
                    guard = recovery_report.get("guard") or {}
                    ui.label(f"Script: {guard.get('status', 'chưa rõ')} · nguyên nhân mã xác định: "
                             f"{guard.get('cause', 'chưa rõ')}").classes("sm-note")
                    reconciliation = recovery_report.get("reconciliation") or {}
                    if "groups" in reconciliation:
                        ui.label(f"Đối soát MongoDB: {reconciliation['groups']} nhóm thiết bị, "
                                 f"{reconciliation.get('missing', 0)} số thứ tự còn thiếu.").classes("sm-note")
                else:
                    ui.label("Minh hoạ, không phải trạng thái hiện tại. AI chỉ chọn nhãn; mã kiểm quyết định.").classes("sm-note")
                cause_out = saved.get(case_name + ":cause") or (recovery_report or {}).get("agent", {}).get("diagnosis")
                if cause_out:
                    label = recover_agent.CAUSE_CATALOG.get(cause_out["proposed_cause"], cause_out["proposed_cause"])
                    safe = cause_out["proposed_cause"] in recover_agent.AUTO_SAFE_CAUSES
                    status_chip("ok" if safe else "watch", "Có thể thử phục hồi" if safe else "Cần người xem kỹ")
                    ui.label(label).classes("sm-code")
                    ui.label(_clip(cause_out["hypothesis"])).classes("sm-note").tooltip(str(cause_out["hypothesis"]))
                    ui.label(f"Tin cậy {cause_out['confidence']:.2f} · " + _clip(cause_out["reason"], 50)).classes(
                        "sm-note").tooltip(str(cause_out["reason"]))
                if diagnose_cause is not None:
                    ui.button("Chẩn đoán lại" if cause_out else "Cho AI chẩn đoán nguyên nhân", icon="troubleshoot",
                             on_click=ask_cause).props("unelevated no-caps").classes("sm-btn")
            if extra is not None:
                extra()
            if footnote:
                ui.label(footnote).classes("sm-source")

    async def ask() -> None:
        area.clear()
        with area:
            state_panel("loading", "AI agent đang đi tìm", "Có thể mất vài phút.")
        try:
            out = await run.io_bound(search_with_gpt, case, items)
        except Exception as exc:
            area.clear()
            with area:
                state_panel("error", "Không gọi được AI agent", f"Lỗi {type(exc).__name__}.",
                            action_label="Quay lại", on_action=draw)
            return
        if out.get("error") and saved.get(case_name):
            ui.notify("AI agent chưa chạy xong, đang giữ kết quả của lượt trước.", color="warning")
        else:
            saved[case_name] = out
        draw()

    async def ask_cause() -> None:
        area.clear()
        with area:
            state_panel("loading", "AI đang chẩn đoán", "Thường mất vài chục giây.")
        try:
            out = await run.io_bound(diagnose_cause)
        except Exception as exc:
            area.clear()
            with area:
                state_panel("error", "Không gọi được AI", f"Lỗi {type(exc).__name__}.",
                            action_label="Quay lại", on_action=draw)
            return
        saved[case_name + ":cause"] = out
        draw()

    draw()
