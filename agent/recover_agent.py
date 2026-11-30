"""Mức 4 cho ca 3 "App SMIOT dừng": chẩn đoán bằng AI -> đề xuất -> người duyệt -> thực thi -> kiểm lại.

`diagnose` chỉ đọc ảnh chụp đã lưu, kể cả ảnh chụp từ EC2 sau ca W3 live.
`run_level4` vẫn là luồng cần người duyệt; W3 live không gọi nó để bật dịch vụ lần nữa.

An toàn cốt lõi: AI KHÔNG tự chạy lệnh và KHÔNG tự quyết an toàn hay không. Nó chỉ được CHỌN MỘT NHÃN
trong danh sách cố định `CAUSE_CATALOG` (không được bịa nhãn khác). CODE tra `AUTO_SAFE_CAUSES` để biết
nhãn đó có được coi là an toàn hay không -- không tin lời AI tự nhận là an toàn.
Việc thực thi luôn đi qua `smiot_recover.execute()` -- bộ mã đã test, giữ nguyên mọi cổng kiểm (dấu hiệu cấm,
phụ thuộc, hạn mức thử, RAM, inode...). Dù AI chọn nhãn an toàn mà thực ra không, các cổng đó vẫn tự chặn.
AI chỉ thêm một lớp giải thích và một bước hỏi người, không thêm quyền hạn mới cho máy.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "aws" / "recovery"))
import smiot_recover as rec  # noqa: E402

from agent import hunt  # noqa: E402

# Nhãn AI được chọn. Mô tả tiếng Việt đưa thẳng vào prompt để AI hiểu đúng ý từng nhãn.
CAUSE_CATALOG: dict[str, str] = {
    "stopped": "Bị dừng nhầm (unit inactive, result success, không có dấu hiệu lỗi)",
    "single_crash": "Sập một lần, chưa rõ lý do gốc, không lặp lại",
    "waiting_dependency": "Đang chờ MongoDB hoặc MQTT lên, app báo lỗi kết nối tới chúng",
    "start_limit": "systemd đã ngừng thử lại (start-limit-hit), lỗi gốc có vẻ đã qua",
    "disk_full_app_logs": "Đầy đĩa, chủ yếu do log của ứng dụng",
    "disk_full_system_logs": "Đầy đĩa, chủ yếu do nhật ký hệ thống",
    "disk_full_cache": "Đầy đĩa, chủ yếu do cache gói cài đặt",
    "inode_full": "Đĩa còn dung lượng nhưng hết số lượng file (inode)",
    "insufficient_memory": "RAM còn trống quá thấp, có thể không đủ để app chạy lại",
    "oom_kill": "Có dấu hiệu hệ thống đã buộc tắt một tiến trình vì hết RAM (OOM-kill)",
    "fd_exhaustion": "Có dấu hiệu hết số file đang mở được phép (too many open files)",
    "code_or_config_error": "Có dấu hiệu lỗi code, thiếu thư viện, sai cấu hình, hoặc nghi hỏng dữ liệu",
    "unknown": "Không đủ bằng chứng để xác định, hoặc nguyên nhân không khớp các nhãn trên",
}
# CODE quyết định, không phải AI: chỉ các nhãn này mới được hỏi người để thử phục hồi.
# Dù AI chọn nhãn này, bộ thực thi (smiot_recover.execute) vẫn tự tìm đúng nguyên nhân và có thể từ chối riêng.
AUTO_SAFE_CAUSES = {"stopped", "single_crash", "waiting_dependency", "start_limit",
                    "disk_full_app_logs", "disk_full_system_logs", "disk_full_cache", "inode_full"}

SYSTEM = (
    "Bạn xem bằng chứng của một lần app SMIOT (nhà kính) bị dừng: trạng thái dịch vụ, chụp hiện trường "
    "(RAM, CPU, từng ổ đĩa và inode, số file mở, uptime, có bị OOM-kill không), và vài chục dòng log gần nhất. "
    "So sánh số đo với 'thresholds' được đưa kèm (ví dụ mem_free_mb dưới mem_min_available_mb là thiếu RAM). "
    "Chỉ đọc, không suy đoán thêm ngoài dữ liệu được đưa. Trả lời bằng tool 'propose' duy nhất: "
    "hypothesis (tiếng Việt, 1 câu, mô tả cụ thể hơn nhãn đã chọn), confidence (0 đến 1), "
    "proposed_cause (chọn ĐÚNG MỘT nhãn trong danh sách cho trước, không tự bịa nhãn khác), "
    "reason (1 câu, bằng chứng nào dẫn tới lựa chọn này)."
)


def tool_specs() -> list[dict]:
    return [{"type": "function", "function": {
        "name": "propose", "description": "Nêu giả thuyết và chọn đúng một nhãn nguyên nhân trong danh sách cho trước.",
        "parameters": {
            "type": "object", "additionalProperties": False,
            "required": ["hypothesis", "confidence", "proposed_cause", "reason"],
            "properties": {
                "hypothesis": {"type": "string"}, "confidence": {"type": "number"},
                "proposed_cause": {"type": "string", "enum": list(CAUSE_CATALOG)},
                "reason": {"type": "string"},
            },
        },
    }}]


class _FrozenHost:
    """Ảnh chụp THẬT lấy từ EC2 ngày 29/11 qua SSM (chỉ đọc), đóng băng lại để demo giao diện.

    KHÔNG tự truy vấn lại máy thật. Dùng khi muốn cho xem pha chẩn đoán trước khi nối trực tiếp
    vào EC2 (việc nối trực tiếp chưa làm, xem outputs/agentic/AGENT_DIEU_TRA_GIA_THUYET.md)."""

    def unit(self) -> dict:
        return {"active": "active", "result": "success", "restarts": 0}

    def logs(self) -> list:
        return []  # chưa chụp kèm log thật trong lần đọc này

    def diagnostics(self) -> dict:
        return {"mem": {"total_mb": 1910, "available_mb": 948, "swap_total_mb": 2047, "swap_used_mb": 684},
                "cpu": {"load1": None, "load5": None, "load15": None, "count": None},
                "disks": [{"filesystem": "/dev/root", "mount": "/", "percent": 60,
                          "available_mb": None, "inode_percent": None}],
                "fd": {"allocated": None, "max": None, "percent": None, "service_limit_nofile": None},
                "host": {"uptime_hours": None, "kernel_version": None, "kernel_errors_seen": None},
                "top_files": [], "kill": {"exec_main_code": None, "exec_main_status": None, "oom_kill_seen": False}}


def demo_ca3_host():
    """Host đóng băng dùng cho khối 'Chẩn đoán nguyên nhân' trên web, không phải kết nối thật."""
    return _FrozenHost()


def evidence_pack(host) -> dict:
    """Những gì AI được xem. Không gồm bí mật; log đã che trước khi đưa ra ngoài."""
    unit = host.unit()
    try:
        diag = rec.summarize_diagnostics(host.diagnostics())
    except Exception as exc:
        diag = {"error": type(exc).__name__}
    history = host.logs() or []
    tail = [rec.redact(text) for _, text in rec.current_run(history)[-40:]]
    thresholds = {"mem_min_available_mb": rec.MEM_MIN_AVAILABLE_MB,  # so "mem_free_mb" voi so nay, duoi la thieu RAM
                 "disk_limit_percent": rec.DISK_LIMIT, "inode_limit_percent": rec.INODE_LIMIT}
    return {"unit_state": unit, "diagnostics": diag, "thresholds": thresholds, "recent_log_tail": tail}


def diagnose(host, send, model: str) -> dict:
    """Gọi AI một lượt: chỉ đọc bằng chứng, không gọi công cụ nào khác, không thực thi gì.

    AI chỉ chọn TÊN nhãn; CODE (không phải AI) tra `AUTO_SAFE_CAUSES` để quyết nhãn đó có được
    coi là an toàn hay không. AI chọn sai hay tự nhận "an toàn" cũng không có tác dụng.
    """
    pack = evidence_pack(host)
    pack["cause_catalog"] = CAUSE_CATALOG
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": hunt.compact(pack)[:6500]}]
    body = send({"model": model, "messages": messages, "tools": tool_specs(),
                "tool_choice": {"type": "function", "function": {"name": "propose"}},
                "max_completion_tokens": 400, "reasoning_effort": "low"})
    call = body["choices"][0]["message"].get("tool_calls") or [None]
    if not call[0]:
        return {"hypothesis": "", "confidence": 0.0, "proposed_cause": "unknown",
                "safe_to_recover": False, "reason": "model_khong_tra_loi_du_dang"}
    try:
        args = json.loads(call[0]["function"].get("arguments") or "{}")
    except ValueError:
        args = {}
    cause = str(args.get("proposed_cause") or "unknown")
    if cause not in CAUSE_CATALOG:  # AI trả về nhãn lạ: không tin, coi như chưa rõ
        cause = "unknown"
    return {"hypothesis": str(args.get("hypothesis") or "")[:300],
            "confidence": max(0.0, min(1.0, float(args.get("confidence") or 0))),
            "proposed_cause": cause, "safe_to_recover": cause in AUTO_SAFE_CAUSES,
            "reason": str(args.get("reason") or "")[:300]}


def run_level4(host, incident_id: str, send, model: str, approve, say=print) -> dict:
    """Vòng đủ bốn bước. NGƯỜI luôn là người quyết định cuối, kể cả khi AI khuyên không nên thử.

    `approve(proposal) -> bool`. Dù người đồng ý bất chấp khuyến nghị của AI, bộ thực thi `rec.execute()`
    vẫn giữ nguyên mọi cổng an toàn cũ (dấu hiệu cấm, phụ thuộc...) và có thể tự từ chối riêng.
    """
    proposal = diagnose(host, send, model)
    label = CAUSE_CATALOG.get(proposal["proposed_cause"], proposal["proposed_cause"])
    say(f"AI chọn nhãn: {proposal['proposed_cause']} ({label})")
    say(f"AI: {proposal['hypothesis']} (tin cậy {proposal['confidence']:.2f}) -- {proposal['reason']}")
    say("Theo nhãn này, CODE xếp vào diện: "
       + ("có thể thử phục hồi" if proposal["safe_to_recover"] else "KHÔNG tự thử, cần người xem kỹ"))
    log: dict = {"proposal": proposal}
    human_ok = bool(approve(proposal))
    log["human_approved"] = human_ok
    if not human_ok:
        log["decision"] = "nguoi_tu_choi"
        say("Người không đồng ý. Dừng, không chạy gì.")
        return log
    say("Người đã đồng ý. Gọi bộ thực thi đã test (mọi cổng an toàn cũ vẫn áp dụng)...")
    before = rec.summarize_diagnostics(host.diagnostics()) if hasattr(host, "diagnostics") else {}
    code, result = rec.execute(host, incident_id, dry_run=False, say=say)
    after = rec.summarize_diagnostics(host.diagnostics()) if hasattr(host, "diagnostics") else {}
    log.update({"decision": "da_thuc_thi", "exit_code": code, "result": result,
                "diagnostics_before": before, "diagnostics_after": after})
    say(f"Kết quả: {result['status']} / {result['detail']} (nguyên nhân máy xác định: {result['cause']})")
    code_cause = str(result.get("cause") or "")
    ai_cause = proposal["proposed_cause"]
    log["ai_cause_matched_code_cause"] = (code_cause == ai_cause or code_cause.startswith(ai_cause + "_"))
    return log
