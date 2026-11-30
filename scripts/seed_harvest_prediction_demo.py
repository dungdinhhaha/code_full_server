"""Create a demo crop cycle linked to Greenhouse A's own telemetry stream.

The farm devices are virtual and remain marked synthetic. This seed creates no
sensor readings and never updates or deletes existing telemetry.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv

EC2_APP_ENV = Path("/etc/smiot/app.env")
if EC2_APP_ENV.is_file():
    load_dotenv(EC2_APP_ENV, override=True)

from service.mongodb_store import collection

FARM_KEY = "greenhouse_a"
LOT_ID = "melon-ai-prediction-demo-v1"
CYCLE_ID = "harvest-ai-prediction-demo-greenhouse-a-v1"
NODE_IDS = [1, 2]
HISTORY_DAYS = 30


def seed() -> dict[str, int | str | list[int] | bool]:
    now = datetime.now(timezone.utc)
    start = datetime.combine(now.date() - timedelta(days=HISTORY_DAYS), time.min, timezone.utc)
    cycle = {
        "_id": CYCLE_ID,
        "farm_key": FARM_KEY,
        "lot_id": LOT_ID,
        "crop_name": "Dưa lưới · demo dự báo AI",
        "crop_key": "melon",
        "cultivar": "Giống mô phỏng · chưa xác định giống thực tế",
        "current_stage": "flowering_fruiting",
        "fruit_set_at": start,
        "harvest_days_min": 33,
        "harvest_days_max": 45,
        "reference_day": 39,
        "actual_harvest_at": None,
        "prediction_input_mode": "operational_farm",
        "prediction_node_ids": NODE_IDS,
        "prediction_training_source": "generated_reference_model",
        "synthetic": True,
        "demo_scenario": "ai_harvest_prediction_demo_v1",
        "updated_at": now,
    }
    collection("crop_cycles").update_one(
        {"_id": CYCLE_ID},
        {"$set": cycle, "$unset": {"prediction_demo_id": "", "prediction_node_id": ""},
         "$setOnInsert": {"created_at": now}},
        upsert=True,
    )
    sample_count = collection("telemetry").count_documents({
        "meta.measurement_type": "node", "meta.farm_key": FARM_KEY,
        "meta.node_id": {"$in": NODE_IDS}, "timestamp": {"$gte": start},
        "source.demo_seed_version": {"$exists": False},
    })
    return {"lot_id": LOT_ID, "farm_key": FARM_KEY, "nodes": NODE_IDS,
            "linked_operational_samples": sample_count, "inserted_samples": 0,
            "synthetic_source": True}


if __name__ == "__main__":
    print(f"Greenhouse A harvest prediction demo linked: {seed()}")
