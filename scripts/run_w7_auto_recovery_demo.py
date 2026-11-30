"""Run a complete synthetic W7 S2 drill and wait for app-owned recovery proof.

This script never fabricates an ACK or writes incident state. It publishes the
fault request, then reads MongoDB until the application records its matching
STOP ACK and three normal post-ACK samples.
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from uuid import uuid4

import paho.mqtt.client as mqtt
from dotenv import load_dotenv
from pymongo import MongoClient


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--farm", default="greenhouse_j")
    parser.add_argument("--node", type=int, choices=(1, 2), default=1)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--poll", type=float, default=5)
    args = parser.parse_args()
    load_dotenv("/etc/smiot/app.env")
    load_dotenv()

    uri = os.getenv("MONGODB_URI")
    database = os.getenv("MONGODB_DATABASE")
    if not uri or not database:
        raise SystemExit("MONGODB_URI and MONGODB_DATABASE are required")
    db = MongoClient(uri, serverSelectionTimeoutMS=5000)[database]
    run_id, command_id = str(uuid4()), str(uuid4())
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"w7-demo-{uuid4().hex[:8]}")
    except AttributeError:
        client = mqtt.Client(client_id=f"w7-demo-{uuid4().hex[:8]}")
    host = os.getenv("MQTT_HOST", "localhost")
    port = int(os.getenv("MQTT_PORT", "1883"))
    connected = __import__("threading").Event()
    acks: list[dict] = []

    def on_connect(cli, userdata, flags, reason_code, properties=None):
        if reason_code in (None, 0):
            cli.subscribe("farm/demo/status", qos=1)
            connected.set()

    def on_message(cli, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode())
            if payload.get("scenario_run_id") == run_id and payload.get("command_id") == command_id:
                acks.append(payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            pass

    client.on_connect, client.on_message = on_connect, on_message
    client.connect(host, port, keepalive=30)
    client.loop_start()
    try:
        if not connected.wait(10):
            raise RuntimeError(f"Cannot connect to MQTT broker {host}:{port}")
        request = {"action": "START_SCENARIO", "scenario_type": "soil_spike",
                   "scenario_code": "S2", "scenario_run_id": run_id,
                   "command_id": command_id, "farm_key": args.farm,
                   "node_id": args.node, "seed": args.seed}
        info = client.publish("farm/demo/control", json.dumps(request), qos=1)
        info.wait_for_publish(5)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Scenario publish failed: {info.rc}")
        deadline = time.monotonic() + args.timeout
        incident = None
        while time.monotonic() < deadline:
            ack = acks[-1] if acks else None
            if ack and ack.get("applied"):
                run = db.scenario_runs.find_one({"_id": run_id, "farm_key": args.farm,
                                                  "node_id": args.node, "scenario_code": "S2"})
                incident_id = run.get("incident_id") if run else None
                if incident_id:
                    incident = db.operational_incidents.find_one({"_id": incident_id})
                    if incident and incident.get("recovery_verification", {}).get("verified"):
                        print(json.dumps({"result": "RECOVERED", "incident_id": incident_id,
                                          "scenario_run_id": run_id,
                                          "decision": (incident.get("w7_diagnosis", {}).get("report", {}).get("action")),
                                          "profile_recovery": incident.get("w7_profile_recovery"),
                                          "verification": incident.get("recovery_verification")}, default=str, indent=2))
                        return 0
                    if incident:
                        print(json.dumps({"state": incident.get("status"),
                                          "incident_id": incident_id,
                                          "decision": incident.get("w7_diagnosis", {}).get("report", {}).get("action"),
                                          "profile_recovery": incident.get("w7_profile_recovery")}, default=str))
            time.sleep(max(1, args.poll))
        raise TimeoutError(json.dumps({"result": "NOT_VERIFIED", "scenario_run_id": run_id,
                                       "incident_id": (incident or {}).get("_id"),
                                       "status": (incident or {}).get("status"),
                                       "profile_recovery": (incident or {}).get("w7_profile_recovery")}, default=str))
    finally:
        client.disconnect()
        client.loop_stop()
        db.client.close()


if __name__ == "__main__":
    raise SystemExit(main())
