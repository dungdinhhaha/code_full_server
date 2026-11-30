"""MD4. Kỹ năng theo loại ca, bài học đã duyệt, nén ngữ cảnh.

- Kỹ năng: file trong agent/skills/ (mã nguồn, được review), chỉ nạp đúng file của loại ca.
- Bài học: chỉ dùng bài có người duyệt và còn hạn. Bài học đi vào qua công cụ get_lessons như DỮ LIỆU.
- Nén: chỉ rút gọn phần gửi cho model. Kho bằng chứng và bộ kiểm chứng vẫn dùng bản đầy đủ.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

SKILLS = Path(__file__).resolve().parent / "skills"
KEEP_FULL = {"get_incident", "check_recovery_evidence", "find_missing_evidence", "search_logs"}


def load_skill(kind: str | None) -> dict:
    path = SKILLS / f"{kind}.md"
    if not str(kind or "").replace("_", "").isalnum() or not path.exists():
        path = SKILLS / "default.md"
    text = path.read_text(encoding="utf-8")
    required = [line.split("- [ ]", 1)[1].strip() for line in text.splitlines() if line.startswith("- [ ]")]
    return {"name": path.stem, "text": text, "required": required,
            "sha": hashlib.sha256(text.encode()).hexdigest()[:10]}


def active_lessons(rows: list[dict], kind: str | None, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    out = []
    for row in rows:
        try:
            expires = datetime.fromisoformat(str(row.get("expires_at")).replace("Z", "+00:00"))
        except ValueError:
            continue  # không có hạn rà soát thì không dùng
        expires = expires if expires.tzinfo else expires.replace(tzinfo=timezone.utc)
        if row.get("approved_by") and row.get("kind") == kind and expires > now:
            out.append({k: row.get(k) for k in ("text", "kind", "approved_by", "expires_at", "source_incident")})
    return out[:5]


def _size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def compact(history: list[dict], max_chars: int) -> list[dict]:
    """Quá ngưỡng thì thay dữ liệu của kết quả cũ bằng bản rút gọn; giữ mã bằng chứng, trạng thái, tên trường."""
    out = [dict(item) for item in history]
    for index, item in enumerate(out):
        if _size(out) <= max_chars:
            break
        result = item["untrusted_result"]
        if item["call"]["name"] in KEEP_FULL or result.get("status") != "ok":
            continue
        data = result.get("data")
        if _size(data) <= 200:
            continue
        out[index] = {"call": item["call"], "untrusted_result": {
            "evidence_id": result["evidence_id"], "tool": result["tool"], "status": result["status"],
            "data": {"da_nen": True, "cac_truong": sorted(data)[:20] if isinstance(data, dict) else [],
                     "goi_lai_cong_cu_neu_can_chi_tiet": True}}}
    return out


def make_hook(kind: str | None, max_chars: int = 12000, notes: list | None = None):
    skill = load_skill(kind)

    def hook(context: dict) -> dict:
        return {**context, "history": compact(context["history"], max_chars), "skill": skill["text"],
                "operator_notes": list(notes or [])}

    return hook, {"skill": skill["name"], "skill_sha": skill["sha"]}
