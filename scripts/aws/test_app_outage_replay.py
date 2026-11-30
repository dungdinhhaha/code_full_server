"""Short EC2 drill: publish synthetic telemetry while the SMIOT app is stopped."""

from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timezone
from urllib.request import urlopen
from uuid import uuid4

import paho.mqtt.client as mqtt
from dotenv import load_dotenv
from pymongo import MongoClient


def _service(*args: str) -> None:
    subprocess.run(["systemctl", *args, "smiot.service"], check=True, timeout=30)


def main() -> None:
    load_dotenv("/etc/smiot/app.env", override=True)
    mongo_uri = os.environ.get("MONGODB_URI")
    if not mongo_uri:
        raise RuntimeError("MONGODB_URI is unavailable")

    boot_id = f"replay-drill-{uuid4().hex}"
    device_id = "smiot-replay-drill-node1"
    farm_key = "replay_drill"  # outside the ten displayed farms
    publisher = mqtt.Client(client_id=f"replay-drill-pub-{uuid4().hex[:12]}")
    stopped = False
    try:
        _service("stop")
        stopped = True
        if subprocess.run(["systemctl", "is-active", "--quiet", "smiot.service"]).returncode == 0:
            raise RuntimeError("app did not stop")
        publisher.connect("127.0.0.1", 1883, 30)
        publisher.loop_start()
        for sequence in (1, 2):
            payload = {
                "farm_key": farm_key, "source": "smiot_demo_stream", "synthetic": True,
                "device_id": device_id, "boot_id": boot_id,
                "sample_sequence": sequence,
                "measured_at": datetime.now(timezone.utc).isoformat(),
                "id6": {"node1": {"device_id": device_id, "boot_id": boot_id,
                                    "sample_sequence": sequence, "at": 29.0,
                                    "ah": 76.0, "st": 26.0, "sh": 40.0,
                                    "sec": 1.2}},
            }
            info = publisher.publish("farm/sensor", json.dumps(payload), qos=1)
            info.wait_for_publish(timeout=5)
            if not info.is_published():
                raise RuntimeError(f"publish failed: sequence={sequence}")
        publisher.disconnect()
        publisher.loop_stop()
    finally:
        if stopped:
            _service("start")

    deadline = time.monotonic() + 90
    health_ok = False
    while time.monotonic() < deadline:
        try:
            with urlopen("http://127.0.0.1:8080/healthz", timeout=3) as response:
                health = json.load(response)
            if health.get("app") == health.get("mongo") == health.get("mqtt") == "ok":
                health_ok = True
                break
        except Exception:
            pass
        time.sleep(1)
    if not health_ok:
        raise RuntimeError("app health did not recover")

    mongo = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
    db = mongo[os.environ.get("MONGODB_DATABASE", "smiot")]
    query = {"meta.farm_key": farm_key, "meta.measurement_type": "node",
             "meta.node_id": 1, "source.device_id": device_id,
             "source.boot_id": boot_id}
    deadline = time.monotonic() + 30
    sequences: list[int] = []
    while time.monotonic() < deadline:
        rows = db.telemetry.find(query, {"source.sequence": 1, "_id": 0})
        sequences = sorted(int(row["source"]["sequence"]) for row in rows)
        if sequences == [1, 2]:
            break
        time.sleep(1)
    mongo.close()
    if sequences != [1, 2]:
        raise RuntimeError(f"MongoDB replay mismatch: sequences={sequences}")
    print(json.dumps({"result": "APP_OUTAGE_REPLAY_OK", "farm_key": farm_key,
                      "boot_id": boot_id, "mongo_sequences": sequences,
                      "health": "ok"}))


if __name__ == "__main__":
    main()
