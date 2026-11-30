"""Test rào chắn (không cần MongoDB) và test tích hợp (cần MongoDB cục bộ).

Test tích hợp chỉ chạy khi đặt AGENT_MONGO_TEST_URI trỏ tới máy cục bộ:
  AGENT_MONGO_TEST_URI=mongodb://127.0.0.1:27018 python -m unittest agent.tests.test_mongo
"""
import json
import os
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

from agent import mongo_store as ms
from agent.core import run_agent
from agent.providers import RuleProvider
from agent.tools import Toolbox, parse_time

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "ca3.json"
IID = "INC-SMIOT-20261115T160115-FA002A5E"
URI = os.getenv("AGENT_MONGO_TEST_URI")


class Guards(unittest.TestCase):
    def test_only_agent_collections_are_writable(self):
        for name in ("operational_incidents", "action_ledger", "telemetry", "users"):
            with self.assertRaises(PermissionError):
                ms.own({}, name)

    def test_remote_servers_are_refused_by_default(self):
        self.assertEqual(ms.check_uri("mongodb://127.0.0.1:27018"), "mongodb://127.0.0.1:27018")
        ms.check_uri("mongodb://u:p@localhost:27017/db?authSource=admin")
        for uri in ("mongodb+srv://u:p@cluster.example.net", "mongodb://10.0.0.5:27017",
                    "mongodb://localhost:27017,db.example.net:27017", "mongodb://localhost@evil.example:27017"):
            with self.assertRaises(ValueError, msg=uri):
                ms.check_uri(uri)
        for uri in (None, "http://127.0.0.1"):
            with self.assertRaises(ValueError):
                ms.check_uri(uri)

    def test_plain_converts_datetimes_as_utc(self):
        out = ms.plain({"a": [datetime(2026, 11, 15, 16, 1, 15)]})
        self.assertEqual(out["a"][0], "2026-11-15T16:01:15+00:00")


@unittest.skipUnless(URI, "cần MongoDB cục bộ (AGENT_MONGO_TEST_URI)")
class Integration(unittest.TestCase):
    def setUp(self):
        from pymongo import MongoClient

        ms.check_uri(URI)
        self.client = MongoClient(URI, serverSelectionTimeoutMS=4000, tz_aware=True)
        self.name = f"agent_test_{uuid.uuid4().hex[:8]}"
        self.db = self.client[self.name]
        self.addCleanup(lambda: (self.client.drop_database(self.name), self.client.close()))
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        incident = data["incident"]
        for key in ("opened_at", "detected_at", "recovered_at"):
            incident[key] = parse_time(incident[key])
        self.db["operational_incidents"].insert_one(incident)  # dữ liệu giả lập cho test, không phải agent ghi
        self.db["agent_workflow_snapshots"].insert_one({"_id": IID, "runs": data["workflow_runs"]})
        ms.ensure_indexes(self.db)

    def run_once(self, run_id, **kw):
        return run_agent(IID, RuleProvider(), Toolbox(ms.MongoSource(self.db, IID), IID),
                         ms.MongoEventLog(self.db, run_id), **kw)

    def test_same_conclusions_as_fixture_and_nothing_outside_agent_changes(self):
        before = self.db["operational_incidents"].find_one({"_id": IID})
        report = self.run_once("run-a")
        self.assertEqual(report["conclusions"], {"service": "da_phuc_hoi", "operations": "chua_du_bang_chung"})
        self.assertIn("sau 3 phút 3 giây", report["summary"]["ket_qua"])
        self.assertEqual(self.db["operational_incidents"].find_one({"_id": IID}), before)
        self.assertGreater(self.db["agent_events"].count_documents({"run_id": "run-a"}), 5)
        self.assertEqual(self.db["action_ledger"].count_documents({}), 0)

    def test_only_one_active_run_per_incident(self):
        ms.start_run(self.db, "run-1", IID, "rule")
        ms.start_run(self.db, "run-1", IID, "rule")  # tiếp tục cùng lượt thì được
        with self.assertRaises(ms.RunAlreadyActive):
            ms.start_run(self.db, "run-2", IID, "rule")
        ms.finish_run(self.db, "run-1", {"stop_reason": "completed", "conclusions": {}})
        ms.start_run(self.db, "run-2", IID, "rule")

    def test_resume_from_mongodb_and_duplicate_sequence_rejected(self):
        from pymongo.errors import DuplicateKeyError

        self.assertIsNone(self.run_once("run-r", stop_after_events=6))
        report = self.run_once("run-r")
        self.assertEqual(report["stop_reason"], "completed")
        seqs = [e["seq"] for e in ms.MongoEventLog(self.db, "run-r").read()]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        with self.assertRaises(DuplicateKeyError):
            self.db["agent_events"].insert_one({"run_id": "run-r", "seq": 1})

    def test_missing_workflow_snapshot_is_blind_spot(self):
        self.db["agent_workflow_snapshots"].delete_many({})
        report = self.run_once("run-b")
        self.assertIn("get_workflow_runs", [b["tool"] for b in report["blind_spots"]])
        self.assertIn("nguồn không đọc được", report["summary"]["con_thieu"])


if __name__ == "__main__":
    unittest.main()
