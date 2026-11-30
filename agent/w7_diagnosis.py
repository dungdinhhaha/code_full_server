"""Explain W7 observations with the recovery agent's configured AI provider."""

from __future__ import annotations

import json
import os
from typing import Callable

from agent import hunt
from agent.core import redact
from agent.live_recovery import AI_URL, MODEL, read_key


def explain(report: dict, send: Callable | None = None) -> dict:
    """Return a bounded hypothesis. The evidence rules own the action policy."""
    if send is None:
        key = read_key(os.getenv("SMIOT_AI_KEY_FILE", "/etc/smiot/ai.key"))
        if not key:
            return {"status": "key_unavailable"}
        send = hunt.chat_sender(AI_URL, key, attempts=1)
    pack = {
        "classification": report.get("classification"),
        "action_under_review": report.get("action"),
        "observations": redact(report.get("evidence") or {}),
    }
    fields = ("hypothesis", "impact", "recommendation", "missing_evidence")
    try:
        body = send({
            "model": MODEL,
            "messages": [
                {"role": "system", "content": (
                    "Bạn điều tra độ ẩm đất trên hệ thống mô phỏng SMIOT. "
                    "Viết bằng tiếng Việt, chỉ dựa trên quan sát đã cung cấp. "
                    "Phân biệt giả thuyết với nguyên nhân đã xác nhận. "
                    "Mô tả bước tiếp theo theo action_under_review. "
                    "Nếu thiếu căn cứ, nói cần đọc thêm gì. "
                    "Mỗi trường là một câu ngắn."
                )},
                {"role": "user", "content": json.dumps(pack, ensure_ascii=False, default=str)[:7000]},
            ],
            "tools": [{"type": "function", "function": {
                "name": "explain_w7", "description": "Báo cáo điều tra W7",
                "parameters": {"type": "object", "additionalProperties": False,
                               "required": list(fields),
                               "properties": {key: {"type": "string"} for key in fields}},
            }}],
            "tool_choice": {"type": "function", "function": {"name": "explain_w7"}},
            "max_completion_tokens": 550,
        })
        call = body["choices"][0]["message"]["tool_calls"][0]["function"]
        args = json.loads(call["arguments"])
        if call["name"] != "explain_w7" or not isinstance(args, dict):
            return {"status": "invalid_response"}
        if not all(isinstance(args.get(key), str) and args[key].strip() for key in fields):
            return {"status": "invalid_response"}
    except (KeyError, IndexError, TypeError, ValueError):
        return {"status": "invalid_response"}
    except Exception:
        return {"status": "provider_unavailable"}
    return {"status": "complete", **{key: redact(args[key].strip()[:350]) for key in fields}}
