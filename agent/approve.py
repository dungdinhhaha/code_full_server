"""Người dùng DUYỆT bằng chứng agent tìm được để gắn vào hồ sơ.

Đây là mã ứng dụng, KHÔNG phải công cụ của agent: model không gọi được. Chỉ ghi vào
`incident_evidence_links`; không sửa hồ sơ, không đổi trạng thái sự cố, không điều khiển gì.
Gỡ thì đánh dấu, không xoá; mọi lần duyệt và gỡ nằm trong `history`.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from agent.evidence_links import LINKS, ensure_indexes

LEVELS = {"chac_chan", "co_kha_nang"}


def link_key(item: str, row: dict) -> str:
    """Khoá ổn định theo nội dung bản ghi: chạy lại agent vẫn nhận ra bản ghi đã gắn."""
    body = "|".join(str(row.get(k) or "") for k in ("source", "at", "content"))
    return f"{item}:{hashlib.sha256(body.encode()).hexdigest()[:24]}"


def active_links(db, incident_id: str) -> dict[str, dict]:
    ensure_indexes(db)
    return {d["source_id"]: d for d in db[LINKS].find({"incident_id": incident_id, "removed_at": None})}


def approve(db, incident_id: str, item: str, row: dict, user: str) -> str:
    """Trả: attached | already_linked."""
    if not (incident_id and item and user) or row.get("level") not in LEVELS:
        raise ValueError("thiếu người duyệt hoặc bản ghi không đủ điều kiện gắn")
    ensure_indexes(db)
    now = datetime.now(timezone.utc)
    identity = {"incident_id": incident_id, "source": row["source"], "source_id": link_key(item, row)}
    existing = db[LINKS].find_one(identity)
    if existing and existing.get("removed_at") is None:
        return "already_linked"
    values = {"item": item, "match_level": row["level"], "approved_by": user, "linked_at": now,
              "linked_by": "agent_found_human_approved", "label": "bo_sung_sau", "event_at": row.get("at"),
              "content": row.get("content"), "code_note": row.get("code_note"),
              "model_reason": row.get("model_reason"), "removed_at": None, "removed_by": None}
    db[LINKS].update_one(identity, {"$set": values, "$push": {"history": {"action": "approve", "by": user, "at": now}}},
                         upsert=True)
    return "attached"


def unlink(db, incident_id: str, source_id: str, user: str) -> bool:
    if not user:
        return False
    now = datetime.now(timezone.utc)
    result = db[LINKS].update_one(
        {"incident_id": incident_id, "source_id": source_id, "removed_at": None},
        {"$set": {"removed_at": now, "removed_by": user},
         "$push": {"history": {"action": "unlink", "by": user, "at": now}}})
    return result.modified_count == 1
