"""Tóm tắt 3 dòng: Sự việc / Kết quả / Còn thiếu. CẢ BA DÒNG do mã lập.

Vì sao: bộ kiểm chứng chỉ biết một mốc giờ có tồn tại trong bằng chứng, không biết mốc đó mang nghĩa gì.
Một model đã viết "workflow thành công lúc 23:03:59" trong khi đó là giờ BẮT ĐẦU, và câu vẫn qua kiểm tra.
Vì vậy mã tự gắn nhãn cho từng mốc từ đúng trường dữ liệu.

Câu của model (nếu có và qua bộ lọc) chỉ là "ghi chú", hiển thị tách riêng, cần người đọc kiểm tra.
"""
from __future__ import annotations

from datetime import timedelta, timezone

VIETNAM = timezone(timedelta(hours=7))
KIND_VI = {"service_down": "dịch vụ ứng dụng dừng", "soil_humidity_flatline": "cảm biến độ ẩm đất đứng số đo"}
MISSING_VI = {
    "fault_started_at": "lúc bắt đầu lỗi",
    "application_logs": "nhật ký ứng dụng",
    "traces": "dấu vết",
    "lot_impact": "lô bị ảnh hưởng",
    "command_record": "kết quả lệnh trong sổ lệnh",
    "command_id_not_in_ledger": "bản ghi sổ lệnh cho một mã lệnh trong hồ sơ",
}
# Lọc ghi chú của model: từ cho thấy câu đang khẳng định nguyên nhân, hành động hoặc mức an toàn.
FORBIDDEN = ("vì ", "do lỗi", "bởi", "nhờ ", "khiến", "nguyên nhân là", "khởi động lại",
             "an toàn", "không bị ảnh hưởng", "đã ổn")
MAX_NOTE_CHARS = 220


def local_text(stamp) -> str | None:
    """datetime (UTC) -> 'HH:MM:SS dd/mm' giờ Việt Nam."""
    return stamp.astimezone(VIETNAM).strftime("%H:%M:%S %d/%m") if stamp else None


def _latest(evidence: dict, tool: str) -> dict:
    found = [e for e in evidence.values() if e["tool"] == tool]
    return found[-1] if found else {}


def _incident(evidence: dict) -> dict:
    item = _latest(evidence, "get_incident")
    return item["data"] if item.get("status") == "ok" else {}


def _label(incident: dict) -> str:
    kind = KIND_VI.get(incident.get("kind"), incident.get("kind") or "sự cố")
    if incident.get("seeded"):
        tag = " (hồ sơ tạo sẵn, không phải vận hành thật)"
    else:
        tag = " (diễn tập, dữ liệu mô phỏng)" if incident.get("synthetic") else ""
    return f"{kind[:1].upper()}{kind[1:]}{tag}."


def _when(text: str, day: str) -> str:
    """Bỏ phần ngày nếu trùng ngày mở hồ sơ."""
    clock, _, date = text.partition(" ")
    return clock if date == day else text


def event_line(evidence: dict) -> str:
    """Diễn biến theo thời gian; mỗi mốc lấy từ đúng một trường nên nhãn không thể bị tráo."""
    incident = _incident(evidence)
    if not incident:
        return "Chưa đọc được hồ sơ sự cố."
    opened = incident.get("opened_local")
    if not opened:
        return f"{_label(incident)} Hồ sơ không ghi giờ mở."
    day = opened.partition(" ")[2]
    runs_item = _latest(evidence, "get_workflow_runs")
    runs = runs_item["data"].get("runs", []) if runs_item.get("status") == "ok" else []
    recovered = incident.get("recovered_local") if incident.get("status") == "recovered" else None

    # (giờ, thứ tự khi trùng giờ, câu)
    main, later = [(opened, 0, f"mở hồ sơ {_when(opened, day)}")], []
    for run in runs:
        result = run.get("recorded_status")
        written = run.get("recorded_local")
        outcome = (f"ghi kết quả {result} lúc {_when(written, day)}" if result and written
                   else "hồ sơ không ghi kết quả")
        if run.get("started_after_recovered"):
            later.append(f"bắt đầu {_when(run['start_local'], day)}, {outcome}")
            continue
        if run.get("start_local"):
            main.append((run["start_local"], 1, f"workflow bắt đầu {_when(run['start_local'], day)}"))
        if result and written:
            main.append((written, 2, f"workflow ghi kết quả {result} {_when(written, day)}"))
        else:
            main.append((run.get("start_local") or opened, 2, "hồ sơ không ghi kết quả lần chạy"))
    farm_item = _latest(evidence, "check_farm_recovery")
    farm = farm_item["data"] if farm_item.get("status") == "ok" else {}
    if farm.get("stuck_samples") and farm.get("stuck_episodes"):
        value = str(farm.get("fault_value")).replace(".", ",")
        episodes = farm["stuck_episodes"]
        for number, part in enumerate(episodes, 1):
            name = f"đợt {number} " if len(episodes) > 1 else ""
            main.append((part["from_local"], 1,
                         f"{name}số đo kẹt {value}% liên tiếp {_when(part['from_local'], day)}–"
                         f"{_when(part['to_local'], day)} ({part['samples']} mẫu)"))
    elif farm.get("stuck_samples"):
        main.append((opened, 1, f"{farm['stuck_samples']} mẫu kẹt (bản ghi cũ không cho biết có liên tục không)"))
    commands_item = _latest(evidence, "reconcile_commands")
    for command in (commands_item.get("data") or {}).get("commands", []) if commands_item.get("status") == "ok" else []:
        if command.get("verified_local"):
            main.append((command["verified_local"], 2,
                         f"lệnh {command['action']} đã xác minh {_when(command['verified_local'], day)}"))
        elif command.get("acked_local"):
            main.append((command["acked_local"], 2,
                         f"lệnh {command['action']} mới ACK {_when(command['acked_local'], day)}"))
    if recovered:
        main.append((recovered, 3, f"hồ sơ ghi phục hồi {_when(recovered, day)}"))
    # Sắp theo (ngày, giờ): chuỗi dạng 'HH:MM:SS dd/mm'.
    main.sort(key=lambda m: (m[0].partition(" ")[2][3:], m[0].partition(" ")[2][:2], m[0], m[1]))
    place = ""
    if incident.get("farm_key") not in (None, "", "_system"):
        place = f" Nhà màng {incident['farm_key']}, nút {incident.get('node_id')}"
        place += f", lô {incident['lot_id']}." if incident.get("lot_id") else "."
    text = f"{_label(incident)}{place} Ngày {day}: " + " → ".join(m[2] for m in main) + "."
    if not recovered:
        text += " Hồ sơ chưa ghi phục hồi."
    if later:
        text += f" Sau mốc phục hồi còn {len(later)} lần chạy: " + "; ".join(later) + "."
    if runs_item.get("status") == "unavailable":
        text += " Không đọc được các lần chạy workflow."
    return text


def _result(conclusions: dict, incident: dict, evidence: dict, why_not: list) -> str:
    operations = ("đủ bằng chứng" if conclusions["operations"] == "du_bang_chung" else "chưa đủ bằng chứng")
    if why_not:
        operations += " (" + "; ".join(why_not) + ")"
    farm = incident.get("farm_key") not in (None, "", "_system")
    subject = "Thiết bị" if farm else "Dịch vụ"
    if conclusions["service"] != "da_phuc_hoi":
        return f"{subject} cần xác minh; vận hành nhà màng {operations}."
    proof = next((e["data"] for e in evidence.values()
                  if e["tool"] == "check_recovery_evidence" and e["status"] == "ok"), {})
    seconds = incident.get("open_to_recovered_s")
    duration = ""
    if seconds is not None:
        hours, minutes = seconds // 3600, seconds % 3600 // 60
        span = (f"{hours} giờ " if hours else "") + f"{minutes} phút {seconds % 60} giây"
        duration = f" sau {span} từ lúc mở hồ sơ"
    age = str(proof.get("newest_sample_age_s")).replace(".", ",")
    basis = (f"HTTP {proof['http_status']}" if "http_status" in proof
             else f"bộ giám sát {proof.get('monitor_state')}, {proof.get('fresh_normal_samples')} mẫu bình thường")
    return (f"{subject} đã phục hồi{duration} ({basis}, mẫu mới nhất cách {age} giây); "
            f"vận hành nhà màng {operations}.")


def _gaps(report: dict) -> str:
    candidates = [m for m in report["missing_evidence"] if m["match_level"] in ("exact", "probable")]
    items = [MISSING_VI.get(m["item"], m["item"])
             + {"not_searched": " (chưa tìm)", "unavailable": " (không đọc được)",
                "not_found": " (đã tìm, không thấy)", "ambiguous": " (khớp mơ hồ)"}.get(m["match_level"], "")
             for m in report["missing_evidence"] if m not in candidates]
    # Bits là đầu vào tuỳ chọn, không tính là thiếu.
    blind = sorted({b["tool"] for b in report["blind_spots"] if b["tool"] != "get_bits_result"})
    if blind:
        items.append("nguồn không đọc được (" + ", ".join(blind) + ")")
    parts = []
    if items:
        parts.append("Chưa có " + ", ".join(items) + ".")
    if candidates:
        parts.append("Chưa gắn vào hồ sơ nhưng đã tìm thấy ứng viên cần xem: "
                     + ", ".join(MISSING_VI.get(m["item"], m["item"]) for m in candidates) + ".")
    return " ".join(parts) or "Không phát hiện mục thiếu trong danh sách kiểm tra."


def _model_note(proposed, evidence: dict, check_claim) -> tuple[str | None, list[str]]:
    if not isinstance(proposed, dict):
        return None, []
    candidate = " ".join(str(proposed.get("text") or "").split())
    reasons = check_claim({"type": "fact", "text": candidate, "evidence": proposed.get("evidence")}, evidence)
    if len(candidate) > MAX_NOTE_CHARS:
        reasons.append("qua_dai")
    reasons += [f"tu_khong_duoc_dung:{w.strip()}" for w in FORBIDDEN if w in candidate.lower()]
    return (None if reasons else candidate), reasons


def build_summary(proposed, report: dict, evidence: dict, check_claim) -> dict:
    note, reasons = _model_note(proposed, evidence, check_claim)
    return {"su_viec": event_line(evidence),
            "ket_qua": _result(report["conclusions"], _incident(evidence), evidence,
                               report.get("operations_reasons") or []),
            "con_thieu": _gaps(report),
            "ghi_chu_model": note, "ghi_chu_bi_loai_vi": reasons}


def format_summary(summary: dict) -> str:
    text = (f"Sự việc  : {summary['su_viec']}\n"
            f"Kết quả  : {summary['ket_qua']}\n"
            f"Còn thiếu: {summary['con_thieu']}")
    if summary.get("ghi_chu_model"):
        text += ("\n\nGhi chú của model (mã chỉ kiểm được con số, KHÔNG kiểm được ý nghĩa; cần người đọc lại):\n"
                 f"  {summary['ghi_chu_model']}")
    return text
