"""Synthetic Wokwi MQTT transport, independent of external monitoring."""
from __future__ import annotations
import hashlib
import json
import math
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
import paho.mqtt.client as mqtt
from dotenv import load_dotenv
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
load_dotenv(PROJECT_ROOT / '.env', override=False)
CHANNEL = os.getenv('WOKWI_CHANNEL', 'greenhouse-a-7f38c2d1').strip()
PUBLIC_MQTT_HOST = os.getenv('WOKWI_MQTT_HOST', 'broker.hivemq.com').strip()
PUBLIC_MQTT_PORT = int(os.getenv('WOKWI_MQTT_PORT', '1883'))
LOCAL_MQTT_HOST = os.getenv('MQTT_HOST', '127.0.0.1').strip()
LOCAL_MQTT_PORT = int(os.getenv('MQTT_PORT', '1883'))
TELEMETRY_TOPIC = f'smiot/wokwi/{CHANNEL}/telemetry'
TRACEABILITY_TOPIC = f'smiot/wokwi/{CHANNEL}/traceability'
COMMAND_TOPIC = f'smiot/wokwi/{CHANNEL}/command'
COMMAND_ACK_TOPIC = f'smiot/wokwi/{CHANNEL}/command/ack'
TRACEABILITY_IMAGE_PATH = PROJECT_ROOT / 'static/device_images/smiot_melon_growth_contact_sheet.jpg'
local_mqtt = None
cloud_mqtt = None
_verified_clear_commands = set()

def create_mqtt_client(client_id: str) -> mqtt.Client:
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    except AttributeError:
        return mqtt.Client(client_id=client_id)

def _publish_wokwi_visual(command: dict, action: str, reason: str) -> bool:
    """Mirror an already verified app action to the optional Wokwi LED only."""
    if cloud_mqtt is None or not cloud_mqtt.is_connected():
        return False
    command_id = str(command.get("command_id") or "")
    wokwi_command = {
        **command,
        "command_id": hashlib.sha256(f"wokwi|{command_id}|{action}".encode("utf-8")).hexdigest()[:32],
        "action": action,
        "reason": reason,
        "target": "wokwi_virtual_led",
        "safe_mode_active": action == "HOLD",
        **{f"bit{i}": 0 for i in range(8)},
    }
    info = cloud_mqtt.publish(COMMAND_TOPIC, json.dumps(wokwi_command, separators=(",", ":")), qos=1, retain=True)
    info.wait_for_publish(timeout=5)
    return info.is_published()

def validate_telemetry(payload: object) -> dict:
    if not isinstance(payload, dict) or payload.get("farm_key") != "greenhouse_a":
        raise ValueError("expected a JSON object for farm_key greenhouse_a")
    nodes = payload.get("id6")
    if not isinstance(nodes, dict):
        raise ValueError("missing id6 node readings")
    for node_name in ("node1", "node2"):
        node = nodes.get(node_name)
        if not isinstance(node, dict):
            raise ValueError(f"missing {node_name} readings")
        for key in ("at", "ah", "st", "sh", "sec"):
            value = float(node[key])
            if not math.isfinite(value):
                raise ValueError(f"{node_name}.{key} must be a finite number")
        if not 0 <= float(node["sh"]) <= 100:
            raise ValueError(f"{node_name}.sh must be between 0 and 100")
    payload["device_name"] = "Wokwi SMIOT Demo"
    payload["source"] = "wokwi_synthetic"
    payload["synthetic"] = True
    payload["bridge_received_at"] = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return payload

def on_cloud_connect(client, userdata, flags, reason_code, properties=None):
    code = getattr(reason_code, "value", reason_code)
    if code == 0:
        client.subscribe(TELEMETRY_TOPIC, qos=1)
        client.subscribe(TRACEABILITY_TOPIC, qos=1)
        client.subscribe(COMMAND_ACK_TOPIC, qos=1)
        print(f"Connected to public MQTT; listening on {TELEMETRY_TOPIC} and {TRACEABILITY_TOPIC}", flush=True)
    else:
        print(f"Public MQTT connection failed: {reason_code}", flush=True)

def on_telemetry(client, userdata, message):
    try:
        payload = validate_telemetry(json.loads(message.payload.decode("utf-8")))
        if local_mqtt is None or not local_mqtt.is_connected():
            raise RuntimeError("local SMIOT MQTT broker is disconnected")
        info = local_mqtt.publish("farm/sensor", json.dumps(payload, separators=(",", ":")), qos=1)
        info.wait_for_publish(timeout=5)
        if not info.is_published():
            raise RuntimeError("local MQTT relay did not confirm publish")
        print(
            f"Relayed Wokwi sample: Node1 soil={payload['id6']['node1']['sh']}%, "
            f"Node2 soil={payload['id6']['node2']['sh']}% -> farm/sensor",
            flush=True,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(f"Rejected/failed Wokwi telemetry: {exc}", flush=True)

def on_traceability(client, userdata, message):
    """Forward synthetic stage metadata; the app serves the image from its image store."""
    try:
        event = json.loads(message.payload.decode("utf-8"))
        if (
            not isinstance(event, dict)
            or event.get("event") != "daily_photo_capture_simulated"
            or event.get("simulated") is not True
            or event.get("farm_key") != "greenhouse_a"
            or event.get("image_asset_id") != "smiot_melon_growth_contact_sheet_v1"
        ):
            raise ValueError("unexpected or non-synthetic traceability event")
        day = int(event["simulated_day"])
        panel = int(event["image_panel"])
        if day < 1 or not 1 <= panel <= 5 or not isinstance(event.get("stage"), str):
            raise ValueError("invalid simulated day, stage, or image panel")
        if local_mqtt is None or not local_mqtt.is_connected():
            raise RuntimeError("local SMIOT MQTT broker is disconnected")
        if not TRACEABILITY_IMAGE_PATH.is_file():
            raise FileNotFoundError(f"image asset is missing: {TRACEABILITY_IMAGE_PATH}")

        metadata = {
            **event,
            "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "image_content_type": "image/jpeg",
        }
        event_info = local_mqtt.publish(
            "farm/traceability/event",
            json.dumps(metadata, separators=(",", ":")),
            qos=1,
            retain=False,
        )
        event_info.wait_for_publish(timeout=10)
        if not event_info.is_published():
            raise RuntimeError("local MQTT broker did not confirm traceability event publish")
        print(
            f"Relayed synthetic growth image: lot={event['lot_id']} day={day} "
            f"stage={event['stage']} panel={panel}; MongoDB receives image path metadata only",
            flush=True,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        print(f"Rejected/failed Wokwi traceability event: {exc}", flush=True)

def on_cloud_message(client, userdata, message):
    if message.topic == TRACEABILITY_TOPIC:
        on_traceability(client, userdata, message)
    elif message.topic == TELEMETRY_TOPIC:
        on_telemetry(client, userdata, message)
    elif message.topic == COMMAND_ACK_TOPIC:
        try:
            ack = json.loads(message.payload.decode("utf-8"))
            if ack.get("source") != "wokwi_synthetic" or ack.get("synthetic") is not True:
                raise ValueError("refusing an unlabelled or non-synthetic device ACK")
            if local_mqtt is None or not local_mqtt.is_connected():
                raise RuntimeError("local SMIOT MQTT broker is disconnected")
            info = local_mqtt.publish("farm/command/ack", json.dumps(ack, separators=(",", ":")), qos=1)
            info.wait_for_publish(timeout=5)
            if not info.is_published():
                raise RuntimeError("local broker did not accept the device ACK")
            print(f"Virtual device ACK recorded: command_id={ack.get('command_id')} output={ack.get('virtual_output')}", flush=True)
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, RuntimeError) as exc:
            print(f"Rejected/failed virtual device ACK: {exc}", flush=True)

def on_local_connect(client, userdata, flags, reason_code, properties=None):
    if getattr(reason_code, 'value', reason_code) == 0:
        client.subscribe('farm/command/event', qos=1)


def on_local_message(client, userdata, message):
    """Mirror recorded safe actions only; broker receipt alone cannot clear HOLD."""
    try:
        payload = json.loads(message.payload.decode('utf-8'))
        if not isinstance(payload, dict) or payload.get('farm_key') != 'greenhouse_a':
            return
        action = str(payload.get('action', '')).upper()
        ledger_state = payload.get('ledger_state')
        if payload.get('synthetic') is not True or not payload.get('command_id'):
            return
        if action == 'HOLD' and ledger_state in {'acknowledged', 'verified'}:
            _publish_wokwi_visual(payload, 'HOLD', 'Local simulated PLC acknowledged safe hold')
        elif action == 'CLEAR' and ledger_state == 'verified':
            proof = payload.get('verification') or {}
            if (proof.get('virtual_pump_outputs_off') is not True
                    or int(proof.get('sample_count', 0)) < 3
                    or not 0 <= float(proof.get('sample_freshness_seconds', float('inf'))) <= 90):
                return
            command_id = payload['command_id']
            if command_id not in _verified_clear_commands:
                if _publish_wokwi_visual(payload, 'CLEAR', 'Local verifier confirmed new samples and safe outputs'):
                    _verified_clear_commands.add(command_id)
                    if len(_verified_clear_commands) > 1000:
                        _verified_clear_commands.clear()
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return


def main():
    global local_mqtt, cloud_mqtt
    if not CHANNEL:
        raise RuntimeError('WOKWI_CHANNEL is required')
    local_mqtt = create_mqtt_client('smiot-wokwi-transport-local')
    local_mqtt.on_connect = on_local_connect
    local_mqtt.on_message = on_local_message
    local_mqtt.connect(LOCAL_MQTT_HOST, LOCAL_MQTT_PORT, keepalive=60)
    local_mqtt.loop_start()
    cloud_mqtt = create_mqtt_client('smiot-wokwi-transport-cloud-' + CHANNEL)
    cloud_mqtt.on_connect = on_cloud_connect
    cloud_mqtt.on_message = on_cloud_message
    try:
        cloud_mqtt.connect(PUBLIC_MQTT_HOST, PUBLIC_MQTT_PORT, keepalive=60)
        cloud_mqtt.loop_start()
        print('Synthetic Wokwi MQTT transport running; local verifier owns recovery', flush=True)
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        cloud_mqtt.disconnect()
        cloud_mqtt.loop_stop()
        local_mqtt.disconnect()
        local_mqtt.loop_stop()


if __name__ == '__main__':
    raise SystemExit(main())
