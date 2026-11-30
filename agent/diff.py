"""MD8. So hai bản ghi lượt chạy, và dựng cây dấu vết + chỉ số từ nhật ký sự kiện.

  python -m agent.diff A.jsonl B.jsonl
  python -m agent.diff --spans A.jsonl

Dấu vết chỉ được XUẤT RA JSON. Chưa gửi lên Datadog.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from agent.core import EventLog


def describe(events: list[dict]) -> dict:
    start = next((e["payload"] for e in events if e["kind"] == "run_started"), {})
    end = next((e["payload"] for e in events if e["kind"] == "run_finished"), {})
    decisions = [e["payload"] for e in events if e["kind"] == "model_decision"]
    results = [e["payload"] if e["kind"] == "tool_result" else e["payload"]["result"]
               for e in events if e["kind"] in ("tool_result", "prefetch_result")]
    return {
        "provider": start.get("provider"), "skill": start.get("skill"), "skill_sha": start.get("skill_sha"),
        "stop_reason": end.get("stop_reason"), "conclusions": end.get("conclusions"),
        "tools": [f"{r['tool']}:{r['status']}" for r in results],
        "evidence": sorted(f"{r['tool']}:{r.get('sha256', '')[:10]}" for r in results),
        "model_calls": len(decisions),
        "tokens": sum((d.get("usage") or {}).get("total_tokens", 0) for d in decisions),
        "model_seconds": round(sum(d.get("latency_s") or 0 for d in decisions), 1),
        "accepted": [c["text"] for c in end.get("accepted_claims", [])],
        "rejected": [f"{c.get('text')} {c.get('reasons')}" for c in end.get("rejected_claims", [])],
        "summary": end.get("summary"),
    }


def compare(a: list[dict], b: list[dict]) -> dict:
    left, right = describe(a), describe(b)
    out = {key: {"a": left[key], "b": right[key]} for key in left if left[key] != right[key]}
    for key in ("accepted", "rejected", "evidence"):
        if key in out:
            out[key] = {"chi_a": [x for x in left[key] if x not in right[key]],
                        "chi_b": [x for x in right[key] if x not in left[key]]}
    return out


def _at(event: dict) -> float:
    return datetime.fromisoformat(event["at"]).timestamp()


def spans(events: list[dict]) -> dict:
    """Cây: workflow -> llm / tool. Thời lượng suy từ giờ ghi giữa hai sự kiện liên tiếp."""
    if not events:
        return {"spans": [], "metrics": {}}
    info = describe(events)
    root = {"kind": "workflow", "name": "smiot.agent.run", "ms": int((_at(events[-1]) - _at(events[0])) * 1000)}
    children, previous = [], events[0]
    for event in events[1:]:
        kind, payload = event["kind"], event["payload"]
        ms = int((_at(event) - _at(previous)) * 1000)
        if kind == "model_decision":
            children.append({"kind": "llm", "name": info["provider"], "ms": ms,
                             "tokens": (payload.get("usage") or {}).get("total_tokens")})
        elif kind in ("tool_result", "prefetch_result", "harness_check"):
            result = payload["result"] if kind == "prefetch_result" else payload
            children.append({"kind": "tool", "name": result["tool"], "ms": ms, "status": result["status"],
                             "by": "model" if kind == "tool_result" else "harness"})
        previous = event
    metrics = {
        "smiot.agent.run": 1, "smiot.agent.steps": len(children),
        "smiot.agent.tool_error": sum(1 for c in children if c.get("status") == "unavailable"),
        "smiot.agent.policy_denied": sum(1 for c in children if c.get("status") == "denied"),
        "smiot.agent.claim_rejected": len(info["rejected"]),
        "smiot.agent.abstain": int((info["conclusions"] or {}).get("service") == "can_xac_minh"),
        "smiot.agent.latency_ms": root["ms"], "smiot.agent.tokens": info["tokens"],
    }
    return {"spans": [{**root, "children": children}], "metrics": metrics}


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="agent.diff")
    parser.add_argument("a")
    parser.add_argument("b", nargs="?")
    parser.add_argument("--spans", action="store_true")
    args = parser.parse_args(argv)
    first = EventLog(Path(args.a)).read() if Path(args.a).exists() else []
    if not first:
        print("không đọc được bản ghi A")
        return 1
    if args.spans:
        print(json.dumps(spans(first), ensure_ascii=False, indent=1))
        return 0
    second = EventLog(Path(args.b)).read() if args.b and Path(args.b).exists() else []
    if not second:
        print("không đọc được bản ghi B")
        return 1
    result = compare(first, second)
    print(json.dumps(result, ensure_ascii=False, indent=1) if result else "Hai lượt không khác nhau.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
