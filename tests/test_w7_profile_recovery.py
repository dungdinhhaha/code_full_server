from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import mongomock

from service.w7_profile_recovery import _verify_profile, request_profile_restore


class W7ProfileRecoveryTests(TestCase):
    def test_restore_publishes_once_and_only_with_exact_safe_scope(self):
        db = mongomock.MongoClient().smiot
        scope = {"farm_key": "greenhouse_a", "node_id": 1, "synthetic": True}
        incident = {"_id": "INC-W7", "kind": "soil_humidity_spike",
                    "scenario_run_id": "run", "status": "open", **scope}
        db.operational_incidents.insert_one(incident)
        db.scenario_runs.insert_one({"_id": "run", "scenario_code": "S2", "status": "started",
                                     "source": "smiot_demo_stream", **scope})
        report = {"incident_id": "INC-W7", "scenario_run_id": "run", **scope,
                  "classification": "synthetic_sensor_spike",
                  "evidence": {"water_flow_lpm": 0, "irrigation_commanded": False,
                               "baseline_soil_humidity_pct": 40}}
        with (patch.dict("os.environ", {"SMIOT_DEMO_MODE": "true", "SMIOT_W7_AUTO_PROFILE_RESTORE": "true"}),
              patch("service.w7_profile_recovery.database", return_value=db),
              patch("service.mqtt.mqtt_client") as client):
            client.publish.return_value = SimpleNamespace(rc=0)
            self.assertFalse(request_profile_restore(incident, {**report, "farm_key": "greenhouse_b"}))
            self.assertTrue(request_profile_restore(incident, report))
            self.assertFalse(request_profile_restore(incident, report))
        client.publish.assert_called_once()
        topic, encoded = client.publish.call_args.args
        self.assertEqual(topic, "farm/demo/control")
        self.assertEqual(json.loads(encoded)["scenario_run_id"], "run")
        self.assertEqual(client.publish.call_args.kwargs["qos"], 1)

    def test_wrong_ack_or_spike_cannot_close_the_incident(self):
        db = mongomock.MongoClient(tz_aware=True).smiot
        requested_at = datetime.now(timezone.utc)
        incident = {
            "_id": "INC-W7", "scenario_run_id": "run", "farm_key": "greenhouse_a",
            "node_id": 1, "status": "recovering", "w7_profile_recovery": {
                "command_id": "stop", "requested_at": requested_at,
                "baseline_soil_humidity_pct": 40, "status": "stop_requested",
            },
        }
        db.operational_incidents.insert_one(incident)
        db.scenario_runs.insert_one({"_id": "run", "farm_key": "greenhouse_a",
                                     "node_id": 1, "status": "stopped"})
        ack_at = requested_at + timedelta(seconds=1)
        ack = {"incident_id": "INC-W7", "scenario_run_id": "run",
               "farm_key": "greenhouse_a", "node_id": 1, "status": "stopped",
               "source": "smiot_demo_stream", "applied": True, "ack_at": ack_at}
        db.scenario_run_events.insert_one({**ack, "command_id": "wrong-command"})
        self.assertFalse(_verify_profile(db, incident))
        db.scenario_run_events.insert_one({**ack, "command_id": "stop"})

        def sample(offset, value, node=1):
            db.telemetry.insert_one({
                "meta": {"farm_key": "greenhouse_a", "node_id": node, "measurement_type": "node"},
                "source": {"source": "smiot_demo_stream"},
                "readings": {"soil_hum": value}, "timestamp": ack_at + timedelta(seconds=offset),
            })

        sample(1, 41)
        sample(2, 42)
        sample(3, 41, node=2)
        self.assertFalse(_verify_profile(db, incident))
        sample(4, 90)
        self.assertFalse(_verify_profile(db, incident))
        sample(5, 41)
        sample(6, 40)
        sample(7, 42)
        self.assertTrue(_verify_profile(db, incident))
        self.assertEqual(db.operational_incidents.find_one()["recovery_verification"]["sample_count"], 3)
