"""Bo kiem chung bang ma. Model chi de xuat claim; harness quyet dinh claim nao duoc nhan
va tu suy ra hai ket luan. Model khong tu dat duoc ket luan.

Gioi han: kiem duoc nguon, trang thai, gia tri va con so; KHONG chung minh duoc y nghia
cau chu hay nguyen nhan la dung. Nguoi van phai doc.
"""
from __future__ import annotations

import json
import re
from typing import Any

from agent.summary import build_summary

CLAIM_TYPES = {"fact", "gap", "service_recovered", "operations_ok"}
_ID_LIKE = re.compile(r"\b(?:INC|EV)-[A-Za-z0-9\-]+|\b[0-9a-f]{8}-[0-9a-f-]{27}\b|\b[0-9a-f]{8}…")
_NUMBER = re.compile(r"(?<![A-Za-z_])\d+(?:[.,]\d+)?")


def _values_in(data: Any, key: str) -> list:
    found = []
    if isinstance(data, dict):
        for k, v in data.items():
            if k == key:
                found.append(v)
            found.extend(_values_in(v, key))
    elif isinstance(data, list):
        for item in data:
            found.extend(_values_in(item, key))
    return found


def _numbers(text: str) -> set[str]:
    return {n.replace(",", ".") for n in _NUMBER.findall(_ID_LIKE.sub(" ", text))}


def _proof_ok(proof: dict) -> bool:
    """Dich vu: HTTP 200. Thiet bi/cam bien: monitor OK, du mau binh thuong, dau ra tat. Ca hai can mau moi."""
    age = proof.get("newest_sample_age_s")
    if not isinstance(age, (int, float)) or not 0 <= age <= 120:
        return False
    if "http_status" in proof:
        return proof["http_status"] == 200
    return (proof.get("monitor_state") == "OK" and (proof.get("fresh_normal_samples") or 0) >= 3
            and proof.get("virtual_pump_outputs_off") is True)


def operations_reasons(evidence: dict[str, dict], missing: list, blind: list) -> list[str]:
    """Rong nghia la du bang chung. Model khong anh huong duoc ket qua nay."""
    def data(tool):
        found = [e for e in evidence.values() if e["tool"] == tool and e["status"] == "ok"]
        return found[-1]["data"] if found else None

    incident = data("get_incident")
    if incident is None:
        return ["chưa đọc được hồ sơ"]
    reasons = []
    if incident.get("seeded"):
        reasons.append("hồ sơ tạo sẵn")
    if incident.get("farm_key") in (None, "", "_system"):
        reasons.append("sự cố cấp dịch vụ, không có số đo nhà màng để kiểm")
    else:
        farm, gaps, commands = data("check_farm_recovery"), data("find_data_gaps"), data("reconcile_commands")
        if farm is None:
            reasons.append("chưa kiểm được số đo đúng nhà màng và nút")
        elif not farm["farm_samples_verified"]:
            failed = [k.replace("_", " ") for k, ok in farm["checks"].items() if not ok]
            reasons.append("số đo sau CLEAR chưa đạt: " + ", ".join(failed))
        if gaps is None:
            reasons.append("chưa kiểm được khoảng thiếu mẫu")
        else:
            if gaps["gap_count"]:
                reasons.append(f"có {gaps['gap_count']} khoảng thiếu mẫu")
            if not gaps["window_covers_incident"]:
                reasons.append("dữ liệu không phủ hết thời gian sự cố")
        if commands is None:
            reasons.append("chưa đối chiếu được lệnh")
        else:
            if commands.get("unverified_actions"):
                reasons.append("lệnh " + ", ".join(commands["unverified_actions"]) + " chưa có mốc xác minh")
            if any(not u["linked"] for u in commands.get("unexplained_ids", [])):
                reasons.append("có mã lệnh trong hồ sơ chưa được giải thích")
            if "ban_xac_minh_phuc_hoi_khong_ghi_ma_lenh_HOLD_du_so_lenh_co_HOLD" in commands["mismatches"]:
                reasons.append("bản xác minh phục hồi không ghi lệnh HOLD dù sổ lệnh có")
    if missing:
        reasons.append(f"còn {len(missing)} mục bằng chứng thiếu")
    if [b for b in blind if b["tool"] != "get_bits_result"]:
        reasons.append("có nguồn không đọc được")
    return reasons


def check_claim(claim: Any, evidence: dict[str, dict]) -> list[str]:
    """Tra danh sach ly do tu choi; rong nghia la nhan."""
    if not isinstance(claim, dict) or claim.get("type") not in CLAIM_TYPES or not str(claim.get("text") or "").strip():
        return ["claim_sai_dinh_dang"]
    ids = claim.get("evidence")
    if not isinstance(ids, list) or not ids:
        return ["khong_dan_bang_chung"]
    if any(not isinstance(i, str) or i not in evidence for i in ids):
        return ["bang_chung_khong_ton_tai"]
    cited = [evidence[i] for i in ids]
    reasons: list[str] = []
    if any(c["status"] == "denied" for c in cited):
        reasons.append("dan_ket_qua_bi_tu_choi")
    if claim["type"] != "gap" and any(c["status"] != "ok" for c in cited):
        reasons.append("nguon_thieu_hoac_khong_doc_duoc")
    blob = json.dumps([c["data"] for c in cited], ensure_ascii=False, default=str)
    values = claim.get("values") or {}
    if not isinstance(values, dict):
        return reasons + ["values_sai_dinh_dang"]
    for key, value in values.items():
        if not any(value == seen for c in cited for seen in _values_in(c["data"], key)):
            reasons.append(f"gia_tri_khong_khop:{key}")
    unknown = _numbers(str(claim["text"])) - _numbers(blob)
    if unknown:
        reasons.append("so_trong_cau_khong_co_trong_bang_chung:" + ",".join(sorted(unknown)))

    if claim["type"] in {"service_recovered", "operations_ok"}:
        incidents = [e for e in evidence.values() if e["tool"] == "get_incident" and e["status"] == "ok"]
        if not incidents:
            reasons.append("chua_doc_ho_so")
        elif incidents[-1]["data"].get("seeded"):
            reasons.append("ho_so_tao_san")
        proof = [c["data"] for c in cited if c["tool"] == "check_recovery_evidence" and c["status"] == "ok"]
        if not any(_proof_ok(p) for p in proof):
            reasons.append("thieu_kiem_tra_suc_khoe_hoac_mau_moi")
    if claim["type"] == "operations_ok":
        farm_ok = any(c["tool"] == "check_farm_recovery" and c["data"].get("farm_samples_verified")
                      for c in cited)
        ledger_ok = any(c["tool"] == "get_command_ledger" and c["status"] == "ok" for c in cited)
        if not farm_ok:
            reasons.append("chua_xac_minh_mau_dung_nha_mang")
        if not ledger_ok:
            reasons.append("chua_doi_chieu_so_lenh")
    return reasons


def harness_warnings(evidence: dict[str, dict]) -> list[dict]:
    """Dau hieu suy ra bang ma tu du lieu cong cu, hien du model co nhac toi hay khong."""
    warnings = []
    for evidence_id, item in evidence.items():
        if item["tool"] != "get_workflow_runs" or item["status"] != "ok":
            continue
        for row in item["data"]["runs"]:
            if row.get("started_after_recovered"):
                warnings.append({"code": "run_after_recovered", "instance_id": row["instance_id"],
                                 "seconds": row["seconds_after_recovered"], "steps": row["steps"],
                                 "recorded_status": row.get("recorded_status"),
                                 "evidence_id": evidence_id})
        if any(row.get("empty_trigger_fields") for row in item["data"]["runs"]):
            warnings.append({"code": "empty_trigger_fields", "evidence_id": evidence_id})
    return warnings


def service_proven(evidence: dict[str, dict]) -> bool:
    """Ket luan dich vu do harness tu suy tu bang chung, khong phu thuoc model gan nhan gi."""
    return any(not check_claim({"type": "service_recovered", "text": "dich vu", "evidence": [i]}, evidence)
               for i, e in evidence.items() if e["tool"] == "check_recovery_evidence")


def verify_report(report: Any, evidence: dict[str, dict]) -> dict:
    claims = report.get("claims") if isinstance(report, dict) else None
    accepted, rejected = [], []
    for claim in claims if isinstance(claims, list) else []:
        reasons = check_claim(claim, evidence)
        (rejected if reasons else accepted).append({**claim, "reasons": reasons} if reasons else claim)

    # Diem mu va phan thieu do harness lap, model khong bo duoc.
    blind = [{"tool": e["tool"], "evidence_id": i, "reason": (e["data"] or {}).get("reason")}
             for i, e in evidence.items() if e["status"] == "unavailable"]
    denied = [{"tool": e["tool"], "reason": e["data"].get("reason")}
              for e in evidence.values() if e["status"] == "denied"]
    missing = [m for e in evidence.values() if e["tool"] == "find_missing_evidence" and e["status"] == "ok"
               for m in e["data"]["missing"]]
    why_not = operations_reasons(evidence, missing, blind)
    result = {
        "conclusions": {
            "service": "da_phuc_hoi" if service_proven(evidence) else "can_xac_minh",
            "operations": "chua_du_bang_chung" if why_not else "du_bang_chung",
        },
        "accepted_claims": accepted, "rejected_claims": rejected,
        "warnings": harness_warnings(evidence),
        "operations_reasons": why_not,
        "log_search": next((e["data"] for e in evidence.values()
                            if e["tool"] == "search_logs" and e["status"] == "ok"), None),
        "missing_evidence": missing, "blind_spots": blind, "policy_denials": denied,
        "next_steps": [str(s)[:300] for s in (report.get("next_steps") or [])][:8]
        if isinstance(report, dict) else [],
    }
    result["summary"] = build_summary(report.get("summary") if isinstance(report, dict) else None,
                                      result, evidence, check_claim)
    return result
