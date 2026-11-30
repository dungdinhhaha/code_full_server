"""Tìm và gắn bằng chứng còn thiếu (mục 3A).

PHẦN GẮN LÀ MÃ ỨNG DỤNG, KHÔNG PHẢI CÔNG CỤ CỦA AGENT: không nằm trong danh sách công cụ, model không
gọi được. Chỉ thêm vào `incident_evidence_links`; không sửa hồ sơ, không đổi trạng thái; gỡ thì đánh dấu.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

LINKS = "incident_evidence_links"


def classify(incident: dict, wanted_id: str, candidates: list[dict], unavailable: bool = False) -> str:
    """exact | probable | ambiguous | not_found | unavailable. Mã xếp mức, model không được tự chấm."""
    if unavailable:
        return "unavailable"
    if not candidates:
        return "not_found"
    scoped = [c for c in candidates
              if c.get("farm_key") in (None, incident.get("farm_key"))
              and c.get("node_id") in (None, incident.get("node_id"))]
    owners = {c.get("incident_id") for c in candidates}
    if len(owners - {None}) > 1 or not scoped or len(scoped) != len(candidates) or len(scoped) > 1:
        return "ambiguous"
    only = scoped[0]
    in_dossier = wanted_id in ((incident.get("evidence") or {}).get("action_command_ids") or [])
    if only.get("command_id") == wanted_id and in_dossier and only.get("incident_id") == incident.get("_id"):
        return "exact"
    return "probable"


def ensure_indexes(db) -> None:
    db[LINKS].create_index([("incident_id", 1), ("source", 1), ("source_id", 1)], unique=True,
                           name="one_link_per_source")


def attach(db, incident: dict, wanted_id: str, candidates: list[dict], approved_by: str | None = None) -> str:
    """Trả: attached | already_linked | needs_approval | refused:<mức>."""
    from pymongo.errors import DuplicateKeyError

    level = classify(incident, wanted_id, candidates)
    if level not in ("exact", "probable"):
        return f"refused:{level}"
    if level == "probable" and not approved_by:
        return "needs_approval"
    item = candidates[0]
    body = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
    try:
        db[LINKS].insert_one({
            "incident_id": incident["_id"], "source": item.get("collection"), "source_id": wanted_id,
            "match_level": level, "approved_by": approved_by, "linked_by": "evidence_reconciler",
            "event_at": item.get("at"), "linked_at": datetime.now(timezone.utc), "label": "bo_sung_sau",
            "content_sha256": hashlib.sha256(body.encode()).hexdigest(), "removed_at": None})
    except DuplicateKeyError:
        return "already_linked"
    return "attached"


def detach(db, incident_id: str, source: str, source_id: str, removed_by: str, reason: str) -> bool:
    if not (removed_by and reason):
        return False
    result = db[LINKS].update_one(
        {"incident_id": incident_id, "source": source, "source_id": source_id, "removed_at": None},
        {"$set": {"removed_at": datetime.now(timezone.utc), "removed_by": removed_by, "remove_reason": reason}})
    return result.modified_count == 1
