"""Duyệt và gỡ bằng chứng trên MongoDB cục bộ (đặt AGENT_MONGO_TEST_URI)."""
import os
import unittest
import uuid

from agent import approve, mongo_store as ms

URI = os.getenv("AGENT_MONGO_TEST_URI")
ROW = {"source": "service_logs", "at": "23:00:36 15/11", "content": "dong cuoi", "level": "co_kha_nang"}


@unittest.skipUnless(URI, "can AGENT_MONGO_TEST_URI")
class Approve(unittest.TestCase):
    def setUp(self):
        from pymongo import MongoClient

        ms.check_uri(URI)
        self.client = MongoClient(URI, tz_aware=True, serverSelectionTimeoutMS=4000)
        self.name = f"agent_test_{uuid.uuid4().hex[:8]}"
        self.db = self.client[self.name]
        self.db["operational_incidents"].insert_one({"_id": "INC-1", "status": "recovered", "evidence": {}})

    def tearDown(self):
        self.client.drop_database(self.name)
        self.client.close()

    def test_approve_unlink_and_approve_again_keeps_history(self):
        before = self.db["operational_incidents"].find_one({"_id": "INC-1"})
        self.assertEqual(approve.approve(self.db, "INC-1", "fault_started_at", ROW, "Admin"), "attached")
        self.assertEqual(approve.approve(self.db, "INC-1", "fault_started_at", ROW, "Admin"), "already_linked")
        key = approve.link_key("fault_started_at", ROW)
        self.assertIn(key, approve.active_links(self.db, "INC-1"))
        self.assertTrue(approve.unlink(self.db, "INC-1", key, "Admin"))
        self.assertEqual(approve.active_links(self.db, "INC-1"), {})
        self.assertEqual(approve.approve(self.db, "INC-1", "fault_started_at", ROW, "Admin"), "attached")
        stored = self.db["incident_evidence_links"].find_one({"source_id": key})
        self.assertEqual([h["action"] for h in stored["history"]], ["approve", "unlink", "approve"])
        self.assertEqual(self.db["incident_evidence_links"].count_documents({}), 1)
        self.assertEqual(self.db["operational_incidents"].find_one({"_id": "INC-1"}), before)  # hồ sơ không đổi

    def test_same_record_can_support_two_items(self):
        for item in ("fault_started_at", "application_logs"):
            self.assertEqual(approve.approve(self.db, "INC-1", item, ROW, "Admin"), "attached")
        self.assertEqual(len(approve.active_links(self.db, "INC-1")), 2)

    def test_approval_needs_a_person_and_an_eligible_record(self):
        for user, row in (("", ROW), ("Admin", {**ROW, "level": "mo_ho"})):
            with self.assertRaises(ValueError):
                approve.approve(self.db, "INC-1", "fault_started_at", row, user)
        self.assertEqual(self.db["incident_evidence_links"].count_documents({}), 0)


if __name__ == "__main__":
    unittest.main()
