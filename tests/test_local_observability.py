import unittest
from unittest.mock import patch
from datetime import datetime, timezone

from service import local_observability as local


class Cursor(list):
    def sort(self, *args): return self
    def limit(self, n): return Cursor(self[:n])


class Rows:
    def __init__(self, rows=()): self.rows, self.queries = list(rows), []
    def find(self, query, *args):
        self.queries.append(query)
        return Cursor(self.rows)
    def find_one(self, *args, **kwargs): return self.rows[0] if self.rows else None


class DB(dict):
    def __missing__(self, key):
        self[key] = Rows()
        return self[key]


class LocalObservabilityTests(unittest.TestCase):
    def test_metric_rejects_invalid_and_deduplicates_only_same_gauge(self):
        local._last.clear()
        with patch.object(local, "record_local", return_value=True) as store:
            self.assertFalse(local.record_metric("x", float("nan")))
            self.assertTrue(local.record_metric("x", 0, ["farm:greenhouse_a"]))
            self.assertFalse(local.record_metric("x", 0, ["farm:greenhouse_a"]))
            self.assertTrue(local.record_metric("x", 1, ["farm:greenhouse_a"]))
            self.assertTrue(local.record_metric("x", 1, ["farm:greenhouse_b"]))
            self.assertEqual(store.call_count, 3)

    def test_count_events_are_never_suppressed(self):
        with patch.object(local, "record_local", return_value=True) as store:
            local.record_metric("count", 1, count=True)
            local.record_metric("count", 1, count=True)
            self.assertEqual(store.call_count, 2)

    def test_snapshot_scopes_logs_metrics_and_telemetry_to_incident(self):
        db = DB()
        now = datetime.now(timezone.utc)
        result = local.read_incident_snapshot({"_id": "INC-1", "kind": "soil_humidity_spike",
             "farm_key": "greenhouse_j", "node_id": "node1", "opened_at": now, "status": "recovering"}, db=db)
        self.assertTrue(result["available"])
        self.assertEqual(result["monitor_state"], "Alert")
        self.assertEqual(db["local_incident_logs"].queries[0], {"incident_id": "INC-1"})
        self.assertEqual(db["telemetry"].queries[0]["meta.node_id"], 1)
        self.assertEqual(db["telemetry"].queries[0]["meta.farm_key"], "greenhouse_j")
        self.assertEqual(db["local_metric_samples"].queries[0]["tags.farm"], "greenhouse_j")

    def test_no_recorded_samples_is_explicit(self):
        result = local.read_incident_snapshot({"_id": "INC-1", "kind": "false_offline"}, db=DB())
        self.assertEqual(result["series"], [])
        self.assertEqual(result["metric_error"], "no_recorded_local_samples")

    def test_missing_supervisor_never_claims_monitors_are_ok(self):
        result = local.read_monitor_overview(db=DB())
        self.assertTrue(result["available"])
        self.assertEqual(result["counts"]["OK"], 0)
        self.assertEqual(result["counts"]["No Data"], result["total"])

    def test_web_feedback_does_not_own_canonical_ingestion(self):
        from service.mqtt import owns_ingestion
        with patch.dict("os.environ", {"SMIOT_MQTT_INGEST_OWNER": "worker", "SMIOT_PROCESS_ROLE": "app"}):
            self.assertFalse(owns_ingestion())
        with patch.dict("os.environ", {"SMIOT_MQTT_INGEST_OWNER": "worker", "SMIOT_PROCESS_ROLE": "ingestor"}):
            self.assertTrue(owns_ingestion())

    def test_trace_records_error_and_incident_without_external_sdk(self):
        from service.observability import trace_span
        with patch.object(local, "record_local") as store:
            with self.assertRaises(ValueError):
                with trace_span("test", **{"incident.id": "INC-1"}):
                    raise ValueError("failure")
            row = store.call_args.args[1]
            self.assertTrue(row["error"])
            self.assertEqual(row["incident_id"], "INC-1")

    def test_agent_historical_getter_uses_local_source(self):
        from agent.live_source import datadog_getter
        self.assertTrue(datadog_getter("old-key", "old-app-key").local)

    def test_legacy_metric_emission_never_sends_udp(self):
        from service.datadog_metrics import emit_count, emit_health_gauge
        with patch.object(local, "record_metric") as record:
            emit_health_gauge("health", 0)
            emit_count("failed", value=2)
            self.assertEqual(record.call_count, 2)


if __name__ == "__main__": unittest.main()
