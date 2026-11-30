#!/usr/bin/env python3
"""Headless canonical MQTT consumer, running independently from NiceGUI app."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import sys
import threading
import logging
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ["SMIOT_PROCESS_ROLE"] = "ingestor"
os.environ["SMIOT_MQTT_INGEST_OWNER"] = "worker"


def main():
    from dotenv import load_dotenv
    load_dotenv(os.getenv("SMIOT_ENV_FILE", "/etc/smiot/app.env"))
    from service.mqtt import start_mqtt
    from service.telemetry_health import start_telemetry_health_watchdog
    from service.detector_heartbeat import start_detector_heartbeat
    from service.demo_mode import start_demo_mode
    from service.mongodb_store import collection
    from service import mqtt as ingest
    from service.auth import init_db
    init_db()
    start_mqtt()
    start_telemetry_health_watchdog()
    start_detector_heartbeat()
    start_demo_mode()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    while not stopped.wait(15):
        try:
            collection("supervisor_state").update_one({"_id": "ingestor"}, {"$set": {
                "checked_at": datetime.now(timezone.utc), "source": "mqtt_ingestor",
                "status": "running", "mqtt_connected": bool(ingest.mqtt_client and ingest.mqtt_client.is_connected())}}, upsert=True)
        except Exception as exc:
            logging.getLogger("smiot.ingestor").warning("heartbeat_write_pending error=%s", type(exc).__name__)
    if ingest.mqtt_client:
        ingest.mqtt_client.disconnect()
        ingest.mqtt_client.loop_stop()


if __name__ == "__main__":
    main()
