"""Loi harness: vong lap, ngan sach, nhat ky su kien (chi them), tiep tuc va phat lai.

Trang thai duoc dung lai tu nhat ky su kien, nen tat ngang roi chay lai khong lap buoc da ghi.
Cong cu hien tai chi doc, nen chay lai mot loi goi chua ghi ket qua la an toan.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from agent.verify import verify_report

_SECRET = re.compile(r"(AIza[0-9A-Za-z_\-]{20,}|sk-[A-Za-z0-9_\-*]{12,}|AKIA[0-9A-Z]{16}|"
                     r"[\w.+\-]+@[\w\-]+\.[\w.\-]+)")


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return _SECRET.sub("[da_che]", value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    return value


class Cancelled(Exception):
    """Nguoi dung huy luot chay."""


@dataclass
class Budget:
    max_model_calls: int = 12
    max_tool_calls: int = 10
    max_seconds: float = 90.0


class EventLog:
    """File JSONL, chi them. Ban MongoDB se cai cung ba ham: read, append, path."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def read(self) -> list[dict]:
        if not self.path.exists():
            return []
        events = []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                if number != len(lines) - 1:
                    raise
                # dong cuoi ghi do khi bi tat ngang: cat bo
                self.path.write_text("".join(x + "\n" for x in lines[:-1]), encoding="utf-8")
        return events

    def append(self, kind: str, payload: dict) -> dict:
        event = {"seq": len(self.read()) + 1, "at": datetime.now(timezone.utc).isoformat(),
                 "kind": kind, "payload": redact(payload)}
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        return event


def build_context(incident_id: str, history: list[tuple[dict, dict]], toolbox) -> dict:
    """Ngu canh cho model. Ket qua cong cu la DU LIEU, khong phai lenh."""
    return {
        "incident_id": incident_id,
        "tools": [{"name": n, "description": d, "args": sorted(a)} for n, (_, a, d) in toolbox.registry.items()],
        "history": [{"call": {"name": d.get("name"), "args": d.get("args") or {}},
                     # bo ma bam va ten nguon cho gon ngu canh
                     "untrusted_result": {k: v for k, v in r.items() if k not in ("sha256", "source")}}
                    for d, r in history],
    }


PREFETCH = ("get_incident", "check_recovery_evidence", "get_workflow_runs", "get_command_ledger",
            "find_missing_evidence", "get_bits_result", "search_logs")


FARM_PREFETCH = ("check_farm_recovery", "find_data_gaps", "reconcile_commands")


def run_prefetch(toolbox, log: "EventLog", emit) -> None:
    """Harness tu gom bang chung co dinh (khong goi model). Chay tiep thi khong gom lai muc da ghi."""
    def fetch(name: str, args: dict) -> dict:
        for event in log.read():
            if event["kind"] == "prefetch_result" and event["payload"]["call"] == {"name": name, "args": args}:
                return event["payload"]["result"]
        result = toolbox.prefetch(name, args)
        emit("prefetch_result", {"call": {"name": name, "args": args}, "result": result})
        return result

    results = {name: fetch(name, {}) for name in PREFETCH}
    incident = results["get_incident"]
    if incident["status"] == "ok" and incident["data"].get("farm_key") not in (None, "", "_system"):
        for name in FARM_PREFETCH:
            fetch(name, {})
    runs = results["get_workflow_runs"]
    if runs["status"] == "ok":
        for row in runs["data"]["runs"][:5]:
            fetch("get_workflow_run_detail", {"instance_id": row["instance_id"]})


def run_agent(incident_id: str, provider, toolbox, log: EventLog, budget: Budget | None = None,
              on_event=None, stop_after_events: int | None = None, prefetch: bool = False,
              context_hook=None, meta: dict | None = None) -> dict | None:
    budget = budget or Budget()
    events = log.read()
    done = next((e for e in events if e["kind"] == "run_finished"), None)
    if done:
        return done["payload"]

    def emit(kind: str, payload: dict):
        event = log.append(kind, payload)
        if on_event:
            on_event(event)
        return event

    if not events:
        emit("run_started", {"run_id": f"run-{uuid.uuid4().hex[:12]}", "incident_id": incident_id,
                             "provider": provider.name, "budget": budget.__dict__, **(meta or {})})
    elif events[0]["payload"]["incident_id"] != incident_id:
        raise ValueError("nhat ky thuoc ho so khac")

    def finish(evidence: dict, reason: str, history: list, model_calls: int) -> dict:
        """Harness tu chay kiem tra bang chung thieu neu model bo qua hoac dung giua chung."""
        report_input = next((e["payload"].get("report") for e in reversed(log.read())
                             if e["kind"] == "model_decision" and e["payload"].get("type") == "final"), {})
        for name in ("find_missing_evidence", "get_workflow_runs"):
            if any(r["tool"] == name and r["status"] != "denied" for r in evidence.values()):
                continue
            saved = next((e["payload"] for e in log.read()
                          if e["kind"] == "harness_check" and e["payload"]["tool"] == name), None)
            if saved is None:
                saved = toolbox.mandatory(name)
                emit("harness_check", saved)
            evidence = {**evidence, saved["evidence_id"]: saved}
        return _finish(emit, verify_report(report_input, evidence), reason, history, model_calls)

    started = time.monotonic()
    if prefetch:
        run_prefetch(toolbox, log, emit)
    while True:
        events = log.read()
        if stop_after_events is not None and len(events) >= stop_after_events:
            return None  # mo phong tat ngang
        history: list[tuple[dict, dict]] = []
        pending, final = None, None
        model_calls = 0
        model_tools = 0
        for event in events:
            if event["kind"] == "model_decision":
                model_calls += 1
                decision = event["payload"]
                if decision.get("type") == "tool":
                    pending = decision
                else:
                    final = decision
            elif event["kind"] == "prefetch_result":
                history.append((event["payload"]["call"], event["payload"]["result"]))
            elif event["kind"] == "tool_result":
                model_tools += 1
                history.append((pending, event["payload"]))
                pending = None
        evidence = {r["evidence_id"]: r for _, r in history}

        if final is not None:
            return finish(evidence, "completed", history, model_calls)
        if pending is not None:
            if model_tools >= budget.max_tool_calls:
                return finish(evidence, "budget_tool_calls", history, model_calls)
            emit("tool_result", toolbox.call(pending.get("name"), pending.get("args")))
            continue
        if model_calls >= budget.max_model_calls:
            return finish(evidence, "budget_model_calls", history, model_calls)
        if time.monotonic() - started > budget.max_seconds:
            return finish(evidence, "budget_time", history, model_calls)
        try:
            context = build_context(incident_id, history, toolbox)
            context["remaining_tool_calls"] = max(0, budget.max_tool_calls - model_tools)
            if context_hook:
                context = context_hook(context)
            asked = time.monotonic()
            decision = provider.decide(context)
            if isinstance(decision, dict):
                decision = {**decision, "latency_s": round(time.monotonic() - asked, 1)}
        except Cancelled:
            return finish(evidence, "cancelled", history, model_calls)
        except Exception as exc:
            emit("provider_error", {"error": type(exc).__name__, "detail": str(exc)[:600]})
            return finish(evidence, "provider_error", history, model_calls)
        if not isinstance(decision, dict) or decision.get("type") not in {"tool", "final"}:
            emit("provider_error", {"error": "invalid_decision"})
            return finish(evidence, "provider_error", history, model_calls)
        emit("model_decision", decision)


def _finish(emit, report: dict, reason: str, history: list, model_calls: int) -> dict:
    for claim in report["rejected_claims"]:
        emit("claim_rejected", claim)
    payload = {**report, "stop_reason": reason, "tool_calls": len(history), "model_calls": model_calls}
    return emit("run_finished", payload)["payload"]
