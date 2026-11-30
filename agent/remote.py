"""MD6. Hàng việc, tiến trình chạy nền, webhook và quét định kỳ. Chỉ tạo báo cáo.

  python -m agent.remote worker          # xử lý hàng việc
  python -m agent.remote webhook         # nhận sự kiện (chỉ 127.0.0.1, cần AGENT_WEBHOOK_TOKEN)
  python -m agent.remote scan            # chạy theo cron: tìm hồ sơ chưa được xác minh

Cần AGENT_MONGO_URI. CHƯA triển khai lên máy chủ nào, chưa nối Datadog webhook.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from agent import mongo_store
from agent.context import make_hook
from agent.core import Budget, run_agent
from agent.providers import RuleProvider
from agent.tools import Toolbox, is_seeded

INCIDENT_ID = re.compile(r"^INC-[A-Za-z0-9\-]{6,80}$")
LEASE_SECONDS = 700
MAX_ATTEMPTS = 3


def now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_job_indexes(db) -> None:
    jobs = mongo_store.own(db, "agent_jobs")
    # Mỗi hồ sơ chỉ một việc đang chờ: nhiều cảnh báo cùng lúc được gộp lại.
    jobs.create_index([("incident_id", 1)], unique=True, name="one_queued_per_incident",
                      partialFilterExpression={"status": "queued"})
    jobs.create_index([("event_ids", 1)], name="by_event")
    jobs.create_index([("status", 1), ("created_at", 1)], name="queue_order")


def enqueue(db, incident_id: str, event_id: str, origin: str) -> str:
    """Trả: queued | duplicate_event | merged."""
    from pymongo.errors import DuplicateKeyError

    jobs = mongo_store.own(db, "agent_jobs")
    if jobs.find_one({"event_ids": event_id}, {"_id": 1}):
        return "duplicate_event"
    try:
        jobs.insert_one({"_id": f"job-{uuid.uuid4().hex[:12]}", "incident_id": incident_id, "status": "queued",
                         "event_ids": [event_id], "origin": origin, "attempts": 0, "created_at": now(),
                         "run_id": f"run-{uuid.uuid4().hex[:12]}"})
        return "queued"
    except DuplicateKeyError:
        jobs.update_one({"incident_id": incident_id, "status": "queued"}, {"$addToSet": {"event_ids": event_id}})
        return "merged"


def claim(db, worker: str, at: datetime | None = None) -> dict | None:
    """Nhận việc bằng cập nhật nguyên tử. Việc hết hạn giữ (worker chết) được nhận lại, giữ nguyên run_id."""
    from pymongo import ReturnDocument

    at = at or now()
    return mongo_store.own(db, "agent_jobs").find_one_and_update(
        {"attempts": {"$lt": MAX_ATTEMPTS},
         "$or": [{"status": "leased", "lease_until": {"$lt": at}}, {"status": "queued"}]},
        {"$set": {"status": "leased", "lease_until": at + timedelta(seconds=LEASE_SECONDS), "worker": worker},
         "$inc": {"attempts": 1}},
        sort=[("created_at", 1)], return_document=ReturnDocument.AFTER)


def work_one(db, provider_factory=RuleProvider, worker: str = "worker", prefetch: bool = True) -> str | None:
    job = claim(db, worker)
    if job is None:
        return None
    jobs = mongo_store.own(db, "agent_jobs")
    incident_id, run_id = job["incident_id"], job["run_id"]
    try:
        provider = provider_factory()
        mongo_store.start_run(db, run_id, incident_id, provider.name)
        source = mongo_store.MongoSource(db, incident_id)
        row = source.section("incident") or {}
        hook, meta = make_hook(row.get("kind"))
        report = run_agent(incident_id, provider, Toolbox(source, incident_id),
                           mongo_store.MongoEventLog(db, run_id), budget=Budget(max_seconds=600),
                           prefetch=prefetch, context_hook=hook, meta=meta)
        mongo_store.finish_run(db, run_id, report)
        jobs.update_one({"_id": job["_id"]}, {"$set": {"status": "done", "finished_at": now()}})
        return "done"
    except mongo_store.RunAlreadyActive:
        jobs.update_one({"_id": job["_id"]}, {"$set": {"status": "failed", "error": "RunAlreadyActive"}})
        return "failed"
    except Exception as exc:
        # Để lại trạng thái leased: hết hạn giữ thì thử lại, tối đa MAX_ATTEMPTS lần.
        final = job["attempts"] >= MAX_ATTEMPTS
        jobs.update_one({"_id": job["_id"]}, {"$set": {
            "error": type(exc).__name__, **({"status": "failed"} if final else {"lease_until": now()})}})
        if final:
            mongo_store.finish_run(db, run_id, {"stop_reason": "worker_error"})
        return "retry"


def scan(db, limit: int = 5, settle_minutes: int = 5, at: datetime | None = None) -> list[str]:
    """Quét hồ sơ đã phục hồi đủ lâu mà chưa có lượt xác minh xong. Bỏ hồ sơ tạo sẵn."""
    at = at or now()
    queued = []
    rows = db["operational_incidents"].find(
        {"status": "recovered", "recovered_at": {"$lt": at - timedelta(minutes=settle_minutes),
                                                  "$gt": at - timedelta(days=2)}},
        {"_id": 1, "opened_by": 1, "scenario_run_id": 1}).sort("recovered_at", -1).limit(100)
    for row in rows:
        if len(queued) >= limit:
            break
        if is_seeded(row) or db["agent_runs"].find_one({"incident_id": row["_id"], "status": "done"}):
            continue
        if enqueue(db, row["_id"], f"scan:{row['_id']}", "scan") == "queued":
            queued.append(row["_id"])
    return queued


class RateLimit:
    def __init__(self, per_minute: int):
        self.per_minute, self.hits = per_minute, deque()

    def allow(self, at: float | None = None) -> bool:
        at = time.monotonic() if at is None else at
        while self.hits and at - self.hits[0] > 60:
            self.hits.popleft()
        if len(self.hits) >= self.per_minute:
            return False
        self.hits.append(at)
        return True


def handle_webhook(headers, body: bytes, token: str, limiter: RateLimit, push) -> tuple[int, str]:
    """Logic thuần để test được. Sự kiện chỉ đưa việc vào hàng; không đổi hồ sơ."""
    supplied = headers.get("Authorization", "") or ""
    if not supplied.startswith("Bearer ") or not secrets.compare_digest(supplied[7:].encode(), token.encode()):
        return 401, "unauthorized"
    if not limiter.allow():
        return 429, "rate_limited"
    if len(body) > 4096:
        return 413, "payload_too_large"
    try:
        data = json.loads(body.decode("utf-8"))
        incident_id, event_id = str(data["incident_id"]), str(data["event_id"])
    except Exception:
        return 400, "invalid_payload"
    if not INCIDENT_ID.match(incident_id) or not 1 <= len(event_id) <= 120:
        return 422, "invalid_fields"
    return 202, push(incident_id, event_id)


def serve(db, port: int = 8765) -> None:
    token = os.getenv("AGENT_WEBHOOK_TOKEN", "")
    if len(token) < 24:
        raise SystemExit("AGENT_WEBHOOK_TOKEN phải dài ít nhất 24 ký tự")
    limiter = RateLimit(30)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = min(int(self.headers.get("Content-Length") or 0), 4097)
            code, result = handle_webhook(self.headers, self.rfile.read(length), token, limiter,
                                          lambda i, e: enqueue(db, i, e, "webhook"))
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"result": result}).encode())

        def log_message(self, *args):
            pass

    print(f"webhook nghe tại http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="agent.remote")
    parser.add_argument("command", choices=["worker", "webhook", "scan"])
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    db = mongo_store.connect()
    mongo_store.ensure_indexes(db)
    ensure_job_indexes(db)
    if args.command == "webhook":
        serve(db, args.port)
    elif args.command == "scan":
        print("đã đưa vào hàng:", scan(db))
    else:
        while True:
            result = work_one(db)  # model mặc định là kịch bản cố định, không gửi dữ liệu ra ngoài
            if result:
                print("xử lý:", result)
            if args.once:
                break
            if not result:
                time.sleep(5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
