"""Kiểm tra phía nhà màng: số đo sau sự cố, khoảng thiếu, đối chiếu lệnh. Toàn bộ là mã, chỉ đọc.

Các ngưỡng dưới đây là ĐỀ XUẤT, chưa được người hiểu vận hành duyệt.
"""
from __future__ import annotations

from statistics import median

MIN_SAMPLES_AFTER_CLEAR = 3
MAX_SAMPLE_AGE_S = 120


def _series(rows, parse_time):
    out = [(parse_time(t), v) for t, v in rows or []]
    return sorted((t, v) for t, v in out if t is not None)


def farm_recovery(incident: dict, telemetry, ledger, parse_time, local_text) -> tuple[str, dict]:
    series = _series(telemetry, parse_time)
    if not series:
        return "empty", {"reason": "khong_co_so_do_cua_dung_nha_mang_va_nut"}
    fault = (incident.get("observed_fault") or {}).get("value")
    recovered = parse_time(incident.get("recovered_at"))
    clears = [parse_time(r.get("verified_at") or r.get("acknowledged_at"))
              for r in ledger or [] if r.get("action") == "CLEAR"]
    cleared = max((c for c in clears if c), default=None)
    stuck = [t for t, v in series if fault is not None and v == fault]
    # Tách thành từng đợt LIÊN TIẾP: chỉ nêu mốc đầu và cuối sẽ khiến người đọc tưởng kẹt liên tục.
    episodes, run = [], []
    for stamp, value in series + [(None, None)]:
        if stamp is not None and fault is not None and value == fault:
            run.append(stamp)
        elif run:
            episodes.append({"from_local": local_text(run[0]), "to_local": local_text(run[-1]), "samples": len(run)})
            run = []
    other_between = (sum(1 for t, v in series if stuck[0] <= t <= stuck[-1] and v != fault) if stuck else 0)
    window = [(t, v) for t, v in series if cleared and recovered and cleared < t <= recovered]
    values = [v for _, v in window if isinstance(v, (int, float))]
    last = max((t for t, _ in series if recovered and t <= recovered), default=None)
    age = round((recovered - last).total_seconds(), 1) if recovered and last else None
    checks = {
        "du_mau_sau_clear": len(values) >= MIN_SAMPLES_AFTER_CLEAR,
        "so_do_co_thay_doi": len(set(values)) > 1,
        "khong_con_gia_tri_loi": bool(values) and (fault is None or all(v != fault for v in values)),
        "mau_du_moi_luc_dong": age is not None and age <= MAX_SAMPLE_AGE_S,
    }
    return "ok", {
        "farm_key": incident.get("farm_key"), "node_id": incident.get("node_id"), "samples_total": len(series),
        "fault_value": fault, "stuck_samples": len(stuck),
        "stuck_episodes": episodes[:10], "stuck_episode_count": len(episodes),
        "other_samples_between_episodes": other_between,
        "cleared_local": local_text(cleared), "samples_after_clear": len(values),
        "after_clear_min": min(values) if values else None, "after_clear_max": max(values) if values else None,
        "newest_age_at_recovery_s": age, "checks": checks, "farm_samples_verified": all(checks.values()),
        "nguong_de_xuat": {"min_samples": MIN_SAMPLES_AFTER_CLEAR, "max_age_s": MAX_SAMPLE_AGE_S},
    }


def data_gaps(incident: dict, telemetry, parse_time, local_text) -> tuple[str, dict]:
    series = _series(telemetry, parse_time)
    if len(series) < 3:
        return "empty", {"reason": "qua_it_mau_de_tim_khoang_thieu"}
    steps = [(b[0] - a[0]).total_seconds() for a, b in zip(series, series[1:])]
    typical = median(steps)
    limit = max(2 * typical, 90)
    gaps = [{"from_local": local_text(a[0]), "to_local": local_text(b[0]), "seconds": int((b[0] - a[0]).total_seconds())}
            for a, b in zip(series, series[1:]) if (b[0] - a[0]).total_seconds() > limit]
    opened, recovered = parse_time(incident.get("opened_at")), parse_time(incident.get("recovered_at"))
    covers = bool(opened and recovered and series[0][0] <= opened and series[-1][0] >= recovered)
    return "ok", {"typical_interval_s": int(typical), "gap_limit_s": int(limit), "gaps": gaps[:20],
                  "gap_count": len(gaps), "window_covers_incident": covers}


def reconcile_commands(incident: dict, ledger, candidates, links, parse_time, local_text) -> tuple[str, dict]:
    """Mỗi mã lệnh trong hồ sơ: có trong sổ không, tới bước nào; thiếu thì tìm ở nơi khác."""
    ids = list((incident.get("evidence") or {}).get("action_command_ids") or [])
    by_id = {r.get("command_id"): r for r in ledger or []}
    linked = {l["source_id"] for l in links or [] if not l.get("removed_at")}
    commands, unexplained = [], []
    for command_id in ids + [i for i in by_id if i not in ids]:
        row = by_id.get(command_id)
        if row:
            commands.append({"command_id": command_id, "action": row.get("action"), "state": row.get("state"),
                             "acked_local": local_text(parse_time(row.get("acknowledged_at"))),
                             "verified_local": local_text(parse_time(row.get("verified_at"))),
                             "verified": bool(row.get("verified_at"))})
        else:
            found = [c for c in candidates or [] if c.get("command_id") == command_id]
            unexplained.append({"command_id": command_id, "linked": command_id in linked, "candidates": found})
    mismatches = []
    proof = incident.get("recovery_verification") or {}
    holds = [c for c in commands if c["action"] == "HOLD"]
    if holds and "clear_command_id" in proof and not proof.get("prior_hold_command_id"):
        mismatches.append("ban_xac_minh_phuc_hoi_khong_ghi_ma_lenh_HOLD_du_so_lenh_co_HOLD")
    opened, detected = parse_time(incident.get("opened_at")), parse_time(incident.get("detected_at"))
    if opened and detected and (detected - opened).total_seconds() > 60:
        mismatches.append("moc_phat_hien_muon_hon_moc_mo_ho_so")
    if not ids and not by_id:
        return "empty", {"commands": [], "unexplained_ids": [], "mismatches": mismatches, "all_reconciled": False}
    unverified = [c["action"] for c in commands if not c["verified"]]
    return "ok", {"commands": commands, "unexplained_ids": unexplained, "unverified_actions": unverified,
                  "mismatches": mismatches,
                  "all_reconciled": bool(commands) and not unverified and not mismatches
                  and all(u["linked"] for u in unexplained)}
