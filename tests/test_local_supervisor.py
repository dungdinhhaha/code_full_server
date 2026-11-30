"""Exercise recovery decisions without touching systemd, MQTT or a live database."""
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from service.local_supervisor import Journal, Settings, Supervisor, MongoStore, metric_observations, detector_observations


class Store:
    def __init__(self):
        self.events = []

    def event(self, event):
        self.events.append(event)

    def heartbeat(self, state, now):
        pass


class LocalSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = 10000.0
        self.settings = Settings(state_dir=Path(self.tmp.name), auto_recover=True)
        self.journal = Journal(self.settings.state_dir)
        self.store = Store()
        self.calls = []
        self.observations = {
            "app": {"ok": False, "unit": "inactive", "kind": "service_down", "health": {"http_status": 200}},
            "mongodb": {"ok": True, "kind": "dependency_degraded"},
            "mqtt": {"ok": True, "kind": "dependency_degraded"},
            "telemetry": {"ok": True, "latest_at": datetime.fromtimestamp(self.clock - 5, timezone.utc).isoformat(), "kind": "telemetry_stale", "age_seconds": 5},
        }
        self.worker = Supervisor(self.settings, self.journal, lambda: self.observations,
                                 self.store, self.recover, lambda: self.clock)

    def recover(self, incident):
        self.calls.append(incident)
        return {"status": "recovered", "actions": ["start"]}

    def tick(self):
        self.clock += 15
        return self.worker.tick()

    def test_debounce_no_restart_on_first_failure(self):
        self.tick()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.store.events, [])

    def test_one_incident_one_action_no_retry_storm(self):
        for _ in range(5):
            self.tick()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([x["event"] for x in self.store.events], ["detected", "action_requested", "action_result"])

    def test_disabled_auto_still_detects(self):
        self.settings.auto_recover = False
        self.tick(); self.tick()
        self.assertEqual(len(self.store.events), 1)
        self.assertEqual(self.calls, [])

    def test_active_unhealthy_app_never_restarted(self):
        self.observations["app"]["unit"] = "active"
        self.tick(); self.tick()
        self.assertEqual(self.calls, [])

    def test_dependency_down_blocks_guard(self):
        self.observations["mongodb"]["ok"] = False
        self.tick(); self.tick()
        self.assertEqual(self.calls, [])
        self.assertEqual(sum(x["event"] == "detected" for x in self.store.events), 2)

    def test_http_only_and_old_data_cannot_close(self):
        self.tick(); self.tick()
        self.observations["app"]["ok"] = True
        self.observations["app"]["unit"] = "active"
        self.tick()
        self.assertFalse(any(x["event"] == "recovered" for x in self.store.events))

    def test_recovery_requires_new_fresh_sample(self):
        self.tick(); self.tick()
        incident = self.calls[0]
        self.observations["app"].update(ok=True, unit="active")
        self.observations["telemetry"]["latest_at"] = datetime.fromtimestamp(self.clock + 1, timezone.utc).isoformat()
        self.tick()
        recovered = [x for x in self.store.events if x["event"] == "recovered"]
        self.assertEqual(recovered[0]["incident_id"], incident)
        self.assertGreater(recovered[0]["verification"]["duration_seconds"], 0)
        self.assertEqual(recovered[0]["verification"]["http_status"], 200)
        self.assertEqual(recovered[0]["verification"]["newest_sample_age_s"], 5)

    def test_restart_supervisor_does_not_repeat_action(self):
        self.tick(); self.tick()
        restarted = Supervisor(self.settings, Journal(self.settings.state_dir), lambda: self.observations,
                               self.store, self.recover, lambda: self.clock)
        restarted.tick()
        self.assertEqual(len(self.calls), 1)

    def test_mongo_failure_retains_outbox_in_order(self):
        self.store.event = lambda _: (_ for _ in ()).throw(ConnectionError())
        self.tick(); self.tick()
        self.assertEqual(len(list(self.journal.outbox.glob("*.json"))), 3)
        restored = Store()
        self.journal.flush(restored)
        self.assertEqual([e["event"] for e in restored.events], ["detected", "action_requested", "action_result"])
        self.assertEqual(list(self.journal.outbox.glob("*.json")), [])

    def test_unknown_probe_does_not_close_or_trigger_false_failure(self):
        self.observations["telemetry"]["ok"] = None
        self.tick(); self.tick()
        self.assertIsNone(self.journal.state["checks"]["telemetry"]["incident_id"])

    def test_dependency_case_does_not_close_while_another_dependency_fails(self):
        self.observations["mqtt"]["ok"] = False
        self.tick(); self.tick()
        self.observations["mqtt"]["ok"] = True
        self.observations["telemetry"]["ok"] = False
        self.tick()
        self.assertFalse(any(e["event"] == "recovered" and e["check"] == "mqtt" for e in self.store.events))

    def test_device_signal_clear_is_not_recovery_proof(self):
        self.observations["device"] = {"ok": False, "kind": "plc_safety_trip", "verification_owner": "device_detector"}
        self.tick(); self.tick()
        self.observations["device"]["ok"] = True
        self.tick()
        self.assertFalse(any(e["event"] == "recovered" and e["check"] == "device" for e in self.store.events))


class MongoEvidenceTests(unittest.TestCase):
    def setUp(self):
        import mongomock
        self.db = mongomock.MongoClient().smiot
        self.store = MongoStore(self.db)
        self.base = {"incident_id": "INC-TEST", "check": "app", "kind": "service_down",
                     "created_at": datetime.now(timezone.utc).isoformat()}

    def emit(self, event, **fields):
        self.store.event({**self.base, "_id": event, "event": event, **fields})

    def test_detection_action_verification_records_form_one_incident(self):
        self.emit("detected", observation={"ok": False})
        self.emit("action_requested")
        self.emit("action_result", result={"status": "recovered", "incident_id": "INC-TEST"})
        self.emit("recovered", verification={"verified": True, "fresh_telemetry": True})
        self.assertEqual(self.db.operational_incidents.count_documents({}), 1)
        self.assertEqual(self.db.operational_incidents.find_one()["status"], "recovered")
        command = self.db.action_ledger.find_one()
        self.assertEqual(command["action"], "APP_START")
        self.assertEqual(command["state"], "verified")
        self.assertIn("requested_at", command)
        self.assertIn("verified_at", command)
        self.assertEqual(self.db.agent_recovery_reports.find_one()["agent_status"], "pending")
        self.assertIsInstance(self.db.local_monitor_events.find_one()["timestamp"], datetime)

    def test_existing_detector_incident_is_reused(self):
        self.db.operational_incidents.insert_one({"_id": "INC-EXISTING", "kind": "service_down",
            "farm_key": "_system", "node_id": None, "status": "open"})
        self.emit("detected", observation={"ok": False})
        self.emit("action_requested")
        self.emit("action_result", result={"status": "recovered", "incident_id": "INC-TEST"})
        self.emit("recovered", verification={"verified": True})
        self.assertEqual(self.db.operational_incidents.count_documents({}), 1)
        self.assertEqual(self.db.action_ledger.find_one()["incident_id"], "INC-EXISTING")
        self.assertTrue(all(e["incident_id"] == "INC-EXISTING" for e in self.db.local_monitor_events.find()))

    def test_failure_event_counter_does_not_become_recovery_signal(self):
        self.db.local_metric_samples.insert_one({"metric": "smiot.ai.provider_failure", "type": "count",
            "value": 1, "tags": {}, "timestamp": datetime.now(timezone.utc)})
        result = metric_observations(self.db, datetime.now(timezone.utc))
        self.assertEqual(len(result), 1)
        signal = next(iter(result.values()))
        self.assertFalse(signal["ok"])
        self.assertEqual(signal["kind"], "ai_provider_failure")

    def test_detector_no_heartbeat_fails_after_startup_grace(self):
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        self.assertIsNone(detector_observations(self.db, now, now, farms=["greenhouse_a"])["detector|greenhouse_a"]["ok"])
        self.assertFalse(detector_observations(self.db, now, now - timedelta(seconds=181), farms=["greenhouse_a"])["detector|greenhouse_a"]["ok"])

    def test_detector_stale_value_one_does_not_prove_health(self):
        from datetime import timedelta
        now = datetime.now(timezone.utc)
        self.db.local_metric_samples.insert_one({"metric": "smiot.detector.evaluation_heartbeat",
            "type": "gauge", "value": 1, "tags": {"farm": "greenhouse_a"}, "timestamp": now - timedelta(seconds=181)})
        result = detector_observations(self.db, now, now - timedelta(seconds=600), farms=["greenhouse_a"])
        self.assertFalse(result["detector|greenhouse_a"]["ok"])

    def test_detector_fresh_evaluation_is_healthy(self):
        now = datetime.now(timezone.utc)
        self.db.local_metric_samples.insert_one({"metric": "smiot.detector.evaluation_heartbeat",
            "type": "gauge", "value": 1, "tags": {"farm": "greenhouse_a"}, "timestamp": now})
        result = detector_observations(self.db, now, now, farms=["greenhouse_a"])
        self.assertTrue(result["detector|greenhouse_a"]["ok"])


if __name__ == "__main__":
    unittest.main()

