#!/usr/bin/env python3
"""Read-only installation preflight; never inject data or print credentials."""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
import time
from urllib.request import urlopen


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wait-seconds", type=int, default=120)
    args = parser.parse_args()
    from dotenv import load_dotenv
    from pymongo import MongoClient
    load_dotenv("/etc/smiot/app.env")
    db = MongoClient(os.environ["MONGODB_URI"], serverSelectionTimeoutMS=3000)[os.getenv("MONGODB_DATABASE", "smiot")]
    started = datetime.now(timezone.utc)
    deadline = time.monotonic() + max(1, min(args.wait_seconds, 300))
    last_error = "not_checked"
    while time.monotonic() < deadline:
        try:
            with urlopen("http://127.0.0.1:8080/healthz", timeout=5) as response:
                body = json.loads(response.read(65536))
                if response.status != 200 or any(body.get(name) != "ok" for name in ("app", "mongo", "mqtt")):
                    raise RuntimeError("app_dependency_health_unverified")
            row = db.telemetry.find_one({"timestamp": {"$gt": started}, "source.demo_seed_version": {"$exists": False}},
                                        {"timestamp": 1}, sort=[("timestamp", -1)])
            if not row:
                raise RuntimeError("no_new_telemetry_since_check")
            ingestor = db.supervisor_state.find_one({"_id": "ingestor"}) or {}
            stamp = ingestor.get("checked_at")
            if stamp and stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if not stamp or stamp < started or not ingestor.get("mqtt_connected"):
                raise RuntimeError("ingestor_heartbeat_unverified")
            print(json.dumps({"verified": True, "http": 200, "new_telemetry": True,
                              "ingestor_connected": True, "checked_at": datetime.now(timezone.utc).isoformat()}))
            return 0
        except Exception as exc:
            last_error = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        time.sleep(3)
    print(json.dumps({"verified": False, "reason": last_error}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
