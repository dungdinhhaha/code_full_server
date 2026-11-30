"""Read-only post-restart audit of MQTT telemetry delivered to MongoDB.

The broker replays queued QoS 1 messages. This agent verifies which device
sequences arrived; it never manufactures readings for sequences that did not.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone


def summarize_sequences(rows: list[dict], first: int, last: int) -> dict:
    if first < 0 or last < first or last - first > 100_000:
        raise ValueError("invalid or excessive sequence window")
    stored = {int(row["sequence"]) for row in rows if row.get("sequence") is not None}
    expected = set(range(first, last + 1))
    missing = sorted(expected - stored)
    return {"expected": len(expected), "stored": len(expected & stored),
            "missing_count": len(missing), "missing_sequences": missing[:100],
            "complete": not missing}


def reconcile(farm_key: str, device_id: str, boot_id: str,
              first: int, last: int, node_id: int) -> dict:
    from service.mongodb_store import collection

    query = {"meta.farm_key": farm_key, "meta.measurement_type": "node",
             "meta.node_id": node_id, "source.device_id": device_id,
             "source.boot_id": boot_id, "source.sequence": {"$gte": first, "$lte": last}}
    rows = list(collection("telemetry").find(query, {"source.sequence": 1, "_id": 0}))
    result = summarize_sequences([{"sequence": row.get("source", {}).get("sequence")}
                                  for row in rows], first, last)
    result.update({"farm_key": farm_key, "device_id": device_id,
                   "boot_id": boot_id, "node_id": node_id,
                   "status": "replayed_and_verified" if result["complete"] else "missing_at_source_or_broker"})
    return result


def audit_recent(limit_per_node: int = 200) -> list[dict]:
    """Persist bounded post-reconnect gap reports for all virtual farms."""
    from service.farm_registry import FARM_KEYS
    from service.mongodb_store import collection

    telemetry = collection("telemetry")
    reports = collection("telemetry_reconciliation")
    audited: list[dict] = []
    checked_at = datetime.now(timezone.utc)
    for farm_key in FARM_KEYS:
        for node_id in (1, 2):
            query = {"meta.farm_key": farm_key, "meta.measurement_type": "node",
                     "meta.node_id": node_id, "source.device_id": {"$exists": True},
                     "source.boot_id": {"$exists": True},
                     "source.sequence": {"$exists": True}}
            cursor = telemetry.find(query, {"source.device_id": 1, "source.boot_id": 1,
                                            "source.sequence": 1, "_id": 0}).sort(
                                                "timestamp", -1).limit(limit_per_node)
            groups: dict[tuple[str, str], list[dict]] = {}
            for row in cursor:
                source = row.get("source") or {}
                key = (str(source.get("device_id")), str(source.get("boot_id")))
                groups.setdefault(key, []).append({"sequence": source.get("sequence")})
            for (device_id, boot_id), rows in groups.items():
                try:
                    sequences = [int(row["sequence"]) for row in rows]
                    summary = summarize_sequences(rows, min(sequences), max(sequences))
                except (ValueError, TypeError, KeyError):
                    continue
                report = {**summary, "farm_key": farm_key, "node_id": node_id,
                          "device_id": device_id, "boot_id": boot_id,
                          "checked_at": checked_at,
                          "status": "verified" if summary["complete"] else "missing_samples"}
                reports.update_one(
                    {"farm_key": farm_key, "node_id": node_id,
                     "device_id": device_id, "boot_id": boot_id},
                    {"$set": report}, upsert=True)
                audited.append(report)
    return audited


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify buffered MQTT telemetry after app recovery")
    parser.add_argument("--farm", required=True)
    parser.add_argument("--device", required=True)
    parser.add_argument("--boot", required=True)
    parser.add_argument("--first", type=int, required=True)
    parser.add_argument("--last", type=int, required=True)
    parser.add_argument("--node", type=int, choices=(1, 2), required=True)
    args = parser.parse_args()
    print(json.dumps(reconcile(args.farm, args.device, args.boot,
                               args.first, args.last, args.node), ensure_ascii=False))


if __name__ == "__main__":
    main()
