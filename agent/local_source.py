"""Read-only adapter for agent log tools, backed by this application's MongoDB."""
import re
from datetime import datetime, timezone


class LocalGetter:
    local = True

    def __init__(self, db=None):
        self.db = db

    def __call__(self, path, params=None):
        from service.mongodb_store import database
        db = self.db if self.db is not None else database()
        params = params or {}
        if path != "/api/v2/logs/events":
            raise ConnectionError("Nguồn bên ngoài đã ngừng sử dụng; tra sổ phục hồi nội bộ")
        query = {}
        text = params.get("filter[query]", "")
        match = re.search(r'@incident.id:\s*"([^"]+)"', text)
        if match:
            query["incident_id"] = match.group(1)
        bounds = {}
        for key, op in (("filter[from]", "$gte"), ("filter[to]", "$lte")):
            if params.get(key):
                try:
                    bounds[op] = datetime.fromisoformat(str(params[key]).replace("Z", "+00:00"))
                except ValueError:
                    raise ConnectionError("Khung giờ nhật ký không hợp lệ") from None
        if bounds:
            query["timestamp"] = bounds
        try:
            limit = min(1000, max(1, int(params.get("page[limit]", 1000))))
            rows = list(db["local_incident_logs"].find(query).sort("timestamp", 1).limit(limit + 1))
        except Exception as exc:
            raise ConnectionError("Không đọc được nhật ký nội bộ") from exc
        data = []
        for row in rows[:limit]:
            stamp = row.get("timestamp")
            if isinstance(stamp, datetime):
                stamp = stamp.replace(tzinfo=stamp.tzinfo or timezone.utc).isoformat()
            data.append({"id": str(row.get("_id", "")), "attributes": {
                "timestamp": stamp, "message": row.get("message", ""), "source": "smiot_local"}})
        # The existing reader understands cursor=after. Explicit failure on the
        # second page marks coverage partial rather than silently discarding rows.
        if params.get("page[cursor]"):
            raise ConnectionError("Nhật ký vượt giới hạn đọc; phạm vi chưa đầy đủ")
        return {"data": data, "meta": {"page": {"after": "bounded"} if len(rows) > limit else {}}}


def local_getter(db=None):
    return LocalGetter(db)
