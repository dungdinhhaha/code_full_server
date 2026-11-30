"""Isolated Mosquitto persistent-session drill; does not use farm topics."""

import threading
import time
from uuid import uuid4

import paho.mqtt.client as mqtt


def main():
    suffix = uuid4().hex
    topic = f"smiot/replay/drill/{suffix}"
    client_id = f"smiot-replay-drill-{suffix[:16]}"
    subscribed = threading.Event()
    received = []

    subscriber = mqtt.Client(client_id=client_id, clean_session=False)
    subscriber.on_subscribe = lambda client, userdata, mid, granted_qos: subscribed.set()
    subscriber.connect("127.0.0.1", 1883, 30)
    subscriber.loop_start()
    subscriber.subscribe(topic, qos=1)
    if not subscribed.wait(5):
        raise RuntimeError("subscription was not acknowledged")
    subscriber.disconnect()
    subscriber.loop_stop()

    publisher = mqtt.Client(client_id=f"smiot-replay-pub-{suffix[:16]}")
    publisher.connect("127.0.0.1", 1883, 30)
    publisher.loop_start()
    for value in (b"sample-1", b"sample-2"):
        info = publisher.publish(topic, value, qos=1)
        info.wait_for_publish(timeout=5)
        if not info.is_published():
            raise RuntimeError("QoS 1 publish failed")
    publisher.disconnect()
    publisher.loop_stop()

    subscriber.on_message = lambda client, userdata, msg: received.append(msg.payload)
    subscriber.connect("127.0.0.1", 1883, 30)
    subscriber.loop_start()
    deadline = time.monotonic() + 8
    while len(received) < 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    subscriber.unsubscribe(topic)
    subscriber.disconnect()
    subscriber.loop_stop()
    if received != [b"sample-1", b"sample-2"]:
        raise RuntimeError(f"replay mismatch: received={len(received)}")
    print("MQTT_DURABLE_REPLAY_OK count=2")


if __name__ == "__main__":
    main()
