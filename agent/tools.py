"""Cong cu chi doc, cong chinh sach va kho bang chung.

Pham vi (ho so nao) do harness gan khi tao Toolbox. Model chi chon ten cong cu va
tham so da duoc kiem; moi tham so la deu bi tu choi.
Moi ket qua co trang thai ro: ok | empty | unavailable | denied.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from agent.evidence_links import classify
from agent.farm import data_gaps, farm_recovery, reconcile_commands
from agent.logs import analyze
from agent.summary import local_text

SEEDED_OPENERS = {"six_step_demo_seed"}
SEEDED_RUN_PREFIXES = ("c1-", "c2-", "c3-")


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def is_seeded(incident: dict) -> bool:
    return (incident.get("opened_by") in SEEDED_OPENERS
            or str(incident.get("scenario_run_id") or "").startswith(SEEDED_RUN_PREFIXES))


class FixtureSource:
    """Nguon du lieu tu file da xuat. Nguon MongoDB/Datadog that se cai dat cung giao dien."""

    def __init__(self, path: str | Path):
        self.data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.down: set[str] = set(self.data.get("unavailable_sources") or [])

    def section(self, name: str) -> Any:
        if name in self.down:
            raise ConnectionError(f"{name} unavailable")
        return self.data.get(name)


class Toolbox:
    def __init__(self, source: FixtureSource, incident_id: str):
        self.source = source
        self.incident_id = incident_id
        # ten -> (ham, tham so duoc phep, mo ta)
        self.registry: dict[str, tuple[Callable[..., tuple[str, Any]], set[str], str]] = {
            "get_incident": (self._incident, set(), "Ho so su co va moc thoi gian."),
            "get_workflow_runs": (self._runs, set(), "Cac lan chay workflow gan voi ho so, doi chieu thoi gian."),
            "get_workflow_run_detail": (self._run_detail, {"instance_id"}, "Tung buoc cua mot lan chay co trong ho so."),
            "check_recovery_evidence": (self._recovery, set(), "Bang chung phuc hoi dang co."),
            "get_command_ledger": (self._ledger, set(), "So lenh cua ho so."),
            "find_missing_evidence": (self._missing, set(), "Bang chung con thieu va ung vien tim thay."),
            "get_bits_result": (self._bits, set(), "Ket qua dieu tra cua Bits neu co."),
            "list_required_evidence": (self._required, set(), "Bang chung can co cho loai su co nay."),
            "compute_lot_impact": (self._lot_impact, set(), "Lo trong lien quan theo ho so."),
            "find_similar_incidents": (self._similar, set(), "Ho so cung loai, da loai ho so tao san."),
            "get_lessons": (self._lessons, set(), "Bai hoc da duoc nguoi duyet va con han."),
            "search_logs": (self._search_logs, set(), "Tim trong nhat ky: da tim nguon nao, thay gi, muc khop."),
            "check_farm_recovery": (self._farm_recovery, set(), "So do dung nha mang va nut: ket bao lau, sau CLEAR ra sao."),
            "find_data_gaps": (self._gaps, set(), "Khoang thieu mau quanh su co."),
            "reconcile_commands": (self._reconcile, set(), "Doi chieu tung ma lenh trong ho so voi so lenh."),
        }

    # ---- cong chinh sach ---------------------------------------------------
    def call(self, name: str, args: Any) -> dict:
        args = {} if args is None else args
        if name not in self.registry:
            return self._result(name, "denied", {"reason": "tool_not_allowed"}, "policy")
        func, allowed, _ = self.registry[name]
        if not isinstance(args, dict) or set(args) - allowed or allowed - set(args):
            return self._result(name, "denied", {"reason": "arguments_not_allowed"}, "policy")
        if "instance_id" in args:
            try:
                known = self._load_incident()["evidence"].get("workflow_execution_ids") or []
            except (ConnectionError, KeyError, TypeError):
                return self._result(name, "unavailable", {"reason": "scope_cannot_be_checked"}, "policy")
            if args["instance_id"] not in known:
                return self._result(name, "denied", {"reason": "out_of_scope"}, "policy")
        try:
            status, data = func(**args)
        except ConnectionError as exc:
            return self._result(name, "unavailable", {"reason": str(exc)}, name)
        except Exception as exc:  # loi cong cu khong duoc bien thanh "khong co du lieu"
            return self._result(name, "unavailable", {"reason": type(exc).__name__}, name)
        return self._result(name, status, data, name)

    def prefetch(self, name: str, args: dict) -> dict:
        """Harness gom truoc; van di qua cong chinh sach."""
        return self.call(name, args)

    def mandatory(self, name: str) -> dict:
        """Kiem tra bat buoc do harness goi, khong phu thuoc model."""
        return self.call(name, {})

    @staticmethod
    def _result(tool: str, status: str, data: Any, source: str) -> dict:
        body = json.dumps([tool, status, data], sort_keys=True, ensure_ascii=False, default=str)
        digest = hashlib.sha256(body.encode()).hexdigest()
        return {"evidence_id": f"EV-{digest[:10]}", "tool": tool, "status": status,
                "source": source, "sha256": digest, "data": data}

    # ---- cong cu -----------------------------------------------------------
    def _load_incident(self) -> dict:
        incident = self.source.section("incident")
        if not incident or incident.get("_id") != self.incident_id:
            raise KeyError("incident_not_found")
        return incident

    def _incident(self):
        inc = self._load_incident()
        keys = ("_id", "kind", "status", "farm_key", "node_id", "synthetic", "opened_by",
                "opened_at", "detected_at", "fault_started_at", "recovered_at", "monitor_id")
        data = {k: inc.get(k) for k in keys}
        data["seeded"] = is_seeded(inc)
        # Hồ sơ ĐÃ CÓ gì, để không đề xuất bổ sung thứ đã có.
        ev = inc.get("evidence") or {}
        data["evidence_present"] = {
            "log_events": ev.get("log_events_total", len(ev.get("log_events") or [])),
            "trace_ids": ev.get("trace_ids_total", len(ev.get("trace_ids") or [])),
            "workflow_execution_ids": len(ev.get("workflow_execution_ids") or []),
            "action_command_ids": len(ev.get("action_command_ids") or [])}
        for extra in ("lot_id", "zone_id", "observed_fault", "lot_mapping_source"):
            if inc.get(extra) is not None:
                data[extra] = inc[extra]
        opened, recovered = parse_time(inc.get("opened_at")), parse_time(inc.get("recovered_at"))
        data["open_to_recovered_s"] = int((recovered - opened).total_seconds()) if opened and recovered else None
        # Gio Viet Nam, de nguoi doc va model dung dung mot cach ghi.
        data["opened_local"], data["recovered_local"] = local_text(opened), local_text(recovered)
        return "ok", data

    def _runs(self):
        inc = self._load_incident()
        wanted = inc["evidence"].get("workflow_execution_ids") or []
        runs = [r for r in (self.source.section("workflow_runs") or []) if r["instance_id"] in wanted]
        if not runs:
            return "empty", {"expected": wanted, "runs": []}
        recovered = parse_time(inc.get("recovered_at"))
        recorded = {o.get("workflow_run_id"): o for o in inc["evidence"].get("workflow_observations") or []}
        rows = []
        for run in runs:
            start = parse_time(run.get("start"))
            rows.append({
                "instance_id": run["instance_id"], "status": run.get("status"), "start": run.get("start"),
                "start_local": local_text(start),
                # ket qua nghiep vu ma ho so ghi cho lan chay nay (khac voi trang thai chay cua workflow)
                "recorded_status": (recorded.get(run["instance_id"]) or {}).get("status"),
                "recorded_action_code": (recorded.get(run["instance_id"]) or {}).get("action_code"),
                "recorded_local": local_text(parse_time((recorded.get(run["instance_id"]) or {}).get("observed_at"))),
                "started_after_recovered": bool(recovered and start and start > recovered),
                "seconds_after_recovered": int((start - recovered).total_seconds())
                if recovered and start and start > recovered else None,
                "empty_trigger_fields": sorted(k for k, v in (run.get("trigger") or {}).items() if v in ("", None)),
                "steps": [s["stepName"] for s in run.get("steps", [])],
            })
        found = {r["instance_id"] for r in rows}
        return "ok", {"runs": rows, "count": len(rows), "not_found": sorted(set(wanted) - found)}

    def _run_detail(self, instance_id: str):
        for run in self.source.section("workflow_runs") or []:
            if run["instance_id"] == instance_id:
                return "ok", run
        return "empty", {"instance_id": instance_id}

    def _recovery(self):
        inc = self._load_incident()
        proof = inc.get("recovery_verification")
        if not proof:
            return "empty", {}
        farm_scoped = bool(inc.get("farm_key")) and inc.get("farm_key") != "_system"
        if "newest_sample_age_s" not in proof and "newest_sample_age_seconds" in proof:
            proof = {**proof, "newest_sample_age_s": proof["newest_sample_age_seconds"]}
        # Ban ghi cua verifier cu khong tu chung minh mau nha mang: viec do thuoc check_farm_recovery.
        return "ok", {**proof, "scope": "farm_node" if farm_scoped else "system"}

    def _ledger(self):
        self._load_incident()
        rows = self.source.section("action_ledger") or []
        return ("ok" if rows else "empty"), {"entries": rows, "count": len(rows)}

    def _missing(self):
        inc = self._load_incident()
        ev = inc.get("evidence") or {}
        missing: list[dict] = []

        def gap(item: str, level: str, note: str, candidates: list | None = None):
            missing.append({"item": item, "match_level": level, "note": note, "candidates": candidates or []})

        state, report = self._log_report()

        def log_level() -> tuple[str, str]:
            """Nhan khi khong co ung vien. 'not_found' CHI khi da tim va moi nguon Datadog doc du."""
            if state != "searched":
                return state, "Chua tim trong nhat ky." if state == "not_searched" else "Khong doc duoc nhat ky."
            partial = [s for s in report["searched"] if s["coverage"] not in ("complete", "expired")]
            scope_done = any(s["source"] == "datadog_service_window" for s in report["searched"])
            if partial:
                return "unavailable", "Nhat ky chi doc duoc mot phan."
            if not scope_done:
                return "not_searched", "Moi tim theo ma su co; chua tim theo dich vu va khung gio."
            return "not_found", "Da tim trong " + ", ".join(report["complete_sources"]) + " ma khong thay."

        found = (report or {}).get("findings", [])
        if not inc.get("fault_started_at"):
            windows = [f for f in found if f["kind"] == "fault_start_window"]
            if len(windows) == 1:
                w = windows[0]
                gap("fault_started_at", "probable",
                    f"Ung vien tu nhat ky: app ghi dong cuoi luc {w['last_log_local']}, im lang {w['silence_s']} giay "
                    f"roi ghi dong khoi dong luc {w['restart_log_local']}. Moc dung co the nam giua dong cuoi va luc "
                    f"mo ho so {w['opened_local']}. Can nguoi xac nhan.",
                    [{"source": "datadog_service_window", "at": w["last_log_local"], "command_id": None,
                      "log_ids": w["log_ids"]}])
            elif len(windows) > 1:
                gap("fault_started_at", "ambiguous", "Co nhieu khoang im lang phu hop.")
            else:
                level, note = log_level()
                gap("fault_started_at", level, "Ho so khong ghi luc loi bat dau. " + note)
        logs = [x for x in ev.get("log_events") or [] if x.get("event") != "workflow_notification"]
        if not logs:
            service = next((f for f in found if f["kind"] == "service_logs_in_window"), None)
            if service:
                gap("application_logs", "probable",
                    f"Ho so khong gan nhat ky ung dung. Datadog co {service['count']} dong cua dich vu trong khung "
                    f"gio (khong mang ma su co).",
                    [{"source": "datadog_service_window", "at": service["from"], "command_id": None}])
            else:
                level, note = log_level()
                gap("application_logs", level, "Ho so khong gan nhat ky ung dung. " + note)
        if not ev.get("trace_ids"):
            gap("traces", "not_searched", "Ho so khong co trace. Agent chua tim trace.")
        if not (inc.get("impact") or inc.get("lot_id")):
            gap("lot_impact", "not_searched", "Ho so khong ghi lo trong. Agent chua tim o nguon khac.")
        try:
            ledger = self.source.section("action_ledger") or []
        except ConnectionError as exc:
            gap("command_record", "unavailable", str(exc))
        else:
            known = {r.get("command_id") for r in ledger}
            wanted = ev.get("action_command_ids") or []
            if wanted:
                candidates = self.source.section("command_candidates") or []
                links = {l["source_id"] for l in self.source.section("evidence_links") or []
                         if not l.get("removed_at")}
                for command_id in wanted:
                    if command_id in known or command_id in links:
                        continue
                    found = [c for c in candidates if c.get("command_id") == command_id]
                    level = classify(inc, command_id, found)
                    gap("command_id_not_in_ledger", level,
                        f"Ma {command_id.split(':')[-1]} co trong ho so nhung khong co trong so lenh"
                        + (f"; tim thay o {found[0].get('collection')} (day la ban ghi QUYET DINH, khong phai "
                           "lenh toi thiet bi)." if found and found[0].get("collection") == "operational_decisions"
                           else "."),
                        [{"source": c.get("collection"), "command_id": command_id, "at": c.get("at")} for c in found])
            elif not ledger:
                try:
                    runs = self.source.section("workflow_runs") or []
                except ConnectionError as exc:
                    gap("command_record", "unavailable", str(exc))
                    return "ok", {"missing": missing, "count": len(missing)}
                ids = set(ev.get("workflow_execution_ids") or [])
                found = [{"source": "datadog_workflow_step", "instance_id": r["instance_id"],
                          "step": s["stepName"], "state": s["stepState"], "at": s["startedAt"]}
                         for r in runs if r["instance_id"] in ids
                         for s in r.get("steps", []) if s["stepName"] == "Send_command"]
                gap("command_record", "exact" if found else "not_found",
                    "So lenh trong. Buoc Send_command co ma lan chay trung ho so; moi chung minh buoc da chay, "
                    "chua xem noi dung lenh va ket qua tren may." if found else "Khong thay ban ghi lenh.", found)
        return "ok", {"missing": missing, "count": len(missing)}

    def _log_report(self):
        """(trang thai, du lieu): not_searched | unavailable | searched."""
        inc = self._load_incident()
        try:
            logs = self.source.section("logs")
        except ConnectionError:
            return "unavailable", None
        if logs is None:
            return "not_searched", None
        try:
            runs = self.source.section("workflow_runs") or []
            wanted = set((inc.get("evidence") or {}).get("workflow_execution_ids") or [])
            runs = [r for r in runs if r.get("instance_id") in wanted]
        except ConnectionError:
            runs = []
        return "searched", analyze(inc, logs, runs, parse_time, local_text)

    def _search_logs(self):
        state, report = self._log_report()
        if state == "unavailable":
            raise ConnectionError("logs unavailable")
        if state == "not_searched":
            return "empty", {"reason": "chua_tim_trong_nhat_ky"}
        return "ok", report

    def _farm_scope(self):
        inc = self._load_incident()
        if inc.get("farm_key") in (None, "", "_system"):
            return inc, False
        return inc, True

    def _farm_recovery(self):
        inc, farm = self._farm_scope()
        if not farm:
            return "empty", {"reason": "su_co_cap_dich_vu_khong_co_nha_mang"}
        return farm_recovery(inc, self.source.section("telemetry"), self.source.section("action_ledger"),
                             parse_time, local_text)

    def _gaps(self):
        inc, farm = self._farm_scope()
        if not farm:
            return "empty", {"reason": "su_co_cap_dich_vu_khong_co_nha_mang"}
        return data_gaps(inc, self.source.section("telemetry"), parse_time, local_text)

    def _reconcile(self):
        inc = self._load_incident()
        return reconcile_commands(inc, self.source.section("action_ledger"),
                                  self.source.section("command_candidates"),
                                  self.source.section("evidence_links"), parse_time, local_text)

    def _required(self):
        from agent.context import load_skill

        skill = load_skill(self._load_incident().get("kind"))
        return "ok", {"skill": skill["name"], "required": skill["required"]}

    def _lot_impact(self):
        inc = self._load_incident()
        if inc.get("lot_id") or inc.get("impact"):
            return "ok", {"lot_id": inc.get("lot_id"), "impact": inc.get("impact")}
        if inc.get("farm_key") in (None, "", "_system"):
            return "empty", {"reason": "su_co_cap_dich_vu_ho_so_khong_gan_lo"}
        return "empty", {"reason": "ho_so_khong_ghi_lo"}

    def _similar(self):
        inc = self._load_incident()
        rows = self.source.section("similar_incidents")
        if rows is None:
            raise ConnectionError("chua co nguon ho so tuong tu")
        kept = [{k: r.get(k) for k in ("_id", "kind", "status", "farm_key", "opened_at", "recovered_at")}
                for r in rows if r.get("_id") != inc["_id"] and r.get("kind") == inc.get("kind")
                and not is_seeded(r)]
        return ("ok" if kept else "empty"), {"incidents": kept[:10], "count": len(kept)}

    def _lessons(self):
        from agent.context import active_lessons

        rows = active_lessons(self.source.section("lessons") or [], self._load_incident().get("kind"))
        return ("ok" if rows else "empty"), {"lessons": rows}

    def _bits(self):
        result = self.source.section("bits_result")
        return ("ok", result) if result else ("unavailable", {"reason": "chua co ket qua Bits"})
