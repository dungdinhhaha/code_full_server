"""MD5. Nhiều agent con, mỗi agent một ngữ cảnh, một bộ công cụ, một ngân sách.

- Hai agent khám phá (hồ sơ MongoDB, Datadog) chỉ thấy công cụ của mình.
- Agent phản biện không có công cụ và CHỈ được hạ một ý xuống "cần người xem"; không thêm, không nâng.
- Agent con không đẻ thêm agent. Kết luận cuối vẫn do bộ kiểm chứng suy ra từ bằng chứng gộp.

Chưa chứng minh tốt hơn một agent: cần chạy bộ đánh giá với model thật trước khi dùng mặc định.
"""
from __future__ import annotations

from pathlib import Path

from agent.core import Budget, EventLog, run_agent
from agent.verify import verify_report

CATALOG = {
    "kham_pha_ho_so": ["get_incident", "check_recovery_evidence", "get_command_ledger", "compute_lot_impact",
                       "find_similar_incidents", "find_missing_evidence"],
    "kham_pha_datadog": ["get_incident", "search_logs", "get_workflow_runs", "get_workflow_run_detail", "get_bits_result"],
}


class ScopedToolbox:
    def __init__(self, base, allowed: list[str]):
        self.base, self.allowed = base, set(allowed)
        self.registry = {k: v for k, v in base.registry.items() if k in self.allowed}

    def call(self, name, args):
        if name not in self.allowed:
            return self.base._result(str(name), "denied", {"reason": "ngoai_pham_vi_agent_con"}, "policy")
        return self.base.call(name, args)

    prefetch = call

    def mandatory(self, name):
        return self.base.mandatory(name)  # kiểm tra bắt buộc là việc của harness


def _evidence(events: list[dict]) -> dict:
    found = {}
    for event in events:
        if event["kind"] in ("tool_result", "harness_check", "prefetch_result"):
            item = event["payload"]["result"] if event["kind"] == "prefetch_result" else event["payload"]
            found[item["evidence_id"]] = item
    return found


def run_team(incident_id: str, provider_factory, toolbox, directory: Path, critic=None,
             budget: Budget | None = None) -> dict:
    claims, steps, evidence, members = [], [], {}, []
    for name, allowed in CATALOG.items():
        log = EventLog(Path(directory) / f"{name}.jsonl")
        report = run_agent(incident_id, provider_factory(name), ScopedToolbox(toolbox, allowed), log,
                           budget=budget or Budget(max_tool_calls=8), meta={"role": name})
        events = log.read()
        evidence.update(_evidence(events))
        raw = next((e["payload"].get("report") for e in events
                    if e["kind"] == "model_decision" and e["payload"].get("type") == "final"), None) or {}
        claims += [c for c in raw.get("claims", []) if isinstance(c, dict)]
        steps += [s for s in raw.get("next_steps", []) if s not in steps]
        members.append({"role": name, "stop_reason": report["stop_reason"], "tool_calls": report["tool_calls"],
                        "denied": len(report["policy_denials"])})
    unique, seen = [], set()
    for claim in claims:
        key = (claim.get("type"), claim.get("text"))
        if key not in seen:
            seen.add(key)
            unique.append(claim)
    final = verify_report({"claims": unique, "next_steps": steps}, evidence)

    disputed = []
    if critic is not None and final["accepted_claims"]:
        try:
            answer = critic(final["accepted_claims"], evidence) or []
        except Exception:
            answer = []
        indexes = {a.get("index"): str(a.get("reason"))[:200] for a in answer if isinstance(a, dict)}
        kept = []
        for position, claim in enumerate(final["accepted_claims"]):
            if position in indexes:
                disputed.append({**claim, "phan_bien": indexes[position]})
            else:
                kept.append(claim)
        final["accepted_claims"] = kept
    return {**final, "needs_human_claims": disputed, "members": members}
