"""Mục tiêu của agent trên ca có nhà màng (ca 2): ảnh hưởng, đủ bằng chứng hay chưa, tìm bằng chứng thiếu."""
import copy
import json
import os
import tempfile
import unittest
import uuid
from datetime import timedelta
from pathlib import Path

from agent import evidence_links as links
from agent import mongo_store as ms
from agent.core import EventLog, run_agent
from agent.providers import RuleProvider, ScriptedProvider
from agent.tools import FixtureSource, Toolbox, parse_time

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "ca2.json"
IID = "INC-SMIOT-20261115T030540-1D615E1F"
MISSING_ID = f"{IID}:irrigation-interlock"
URI = os.getenv("AGENT_MONGO_TEST_URI")
FINAL = {"type": "final", "report": {"claims": []}}


def source(change=None):
    src = FixtureSource(FIXTURE)
    src.data = copy.deepcopy(src.data)
    if change:
        change(src.data)
    src.down = set(src.data.get("unavailable_sources") or [])
    return src


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.n = 0

    def run_on(self, src, provider=None):
        self.n += 1
        return run_agent(IID, provider or ScriptedProvider([FINAL]), Toolbox(src, IID),
                         EventLog(Path(self.tmp.name) / f"{self.n}.jsonl"), prefetch=True)


def make_complete(d):
    """Biến thể dựng: bịt mọi lỗ hổng, để kiểm rằng kết luận 'đủ' đạt được khi đáng đạt."""
    inc = d["incident"]
    inc["fault_started_at"] = inc["opened_at"]
    inc["detected_at"] = inc["opened_at"]
    hold = next(r for r in d["action_ledger"] if r["action"] == "HOLD")
    hold["verified_at"] = hold["acknowledged_at"]
    inc["recovery_verification"]["prior_hold_command_id"] = hold["command_id"]
    d["evidence_links"] = [{"source_id": MISSING_ID, "removed_at": None}]
    inc["evidence"]["workflow_execution_ids"] = ["run-1"]
    d["workflow_runs"] = [{"instance_id": "run-1", "status": "Success", "start": inc["detected_at"], "steps": []}]
    d["unavailable_sources"] = []


class Case2(Base):
    def test_farm_impact_and_why_not_enough(self):
        r = self.run_on(source(), RuleProvider())
        self.assertEqual(r["conclusions"], {"service": "da_phuc_hoi", "operations": "chua_du_bang_chung"})
        why = " | ".join(r["operations_reasons"])
        for part in ("HOLD chưa có mốc xác minh", "mã lệnh trong hồ sơ chưa được giải thích", "HOLD dù sổ lệnh"):
            self.assertIn(part, why)
        line = r["summary"]["su_viec"]
        for part in ("greenhouse_a, nút 2, lô melon-lot-local-demo-001",
                     "đợt 1 số đo kẹt 2,4% liên tiếp 10:06:35–10:13:36 (8 mẫu)",
                     "đợt 2 số đo kẹt 2,4% liên tiếp 10:40:39–10:55:41 (16 mẫu)", "HOLD mới ACK", "CLEAR đã xác minh"):
            self.assertIn(part, line)
        self.assertNotIn("(24 mẫu)", line)  # không được gộp hai đợt thành một khoảng liên tục
        gap = next(m for m in r["missing_evidence"] if m["item"] == "command_id_not_in_ledger")
        self.assertEqual((gap["match_level"], gap["candidates"][0]["source"]), ("exact", "operational_decisions"))
        self.assertIn("ban ghi quyet dinh", gap["note"].lower())

    def test_present_evidence_is_visible_to_model(self):
        present = Toolbox(source(), IID).call("get_incident", {})["data"]["evidence_present"]
        self.assertEqual((present["log_events"], present["trace_ids"]), (30, 1917))

    def test_complete_evidence_reaches_sufficient(self):
        r = self.run_on(source(make_complete))
        self.assertEqual(r["operations_reasons"], [])
        self.assertEqual(r["conclusions"]["operations"], "du_bang_chung")

    def test_each_hole_alone_blocks_sufficient(self):
        def stuck_after_clear(d):
            d["telemetry"] = [[t, 2.4] for t, _ in d["telemetry"]]

        def gap_in_data(d):
            d["telemetry"] = d["telemetry"][:60] + d["telemetry"][90:]

        def unverified(d):
            d["action_ledger"][0].pop("verified_at", None)
            d["action_ledger"][0]["verified_at"] = None

        for hole in (stuck_after_clear, gap_in_data, unverified,
                     lambda d: d.update(telemetry=[]), lambda d: d.update(unavailable_sources=["telemetry"]),
                     lambda d: d.update(evidence_links=[]),
                     lambda d: d["incident"].update(scenario_run_id="c2-seeded")):
            def change(d, extra=hole):
                make_complete(d)
                extra(d)
            r = self.run_on(source(change))
            self.assertEqual(r["conclusions"]["operations"], "chua_du_bang_chung", r["operations_reasons"])
            self.assertTrue(r["operations_reasons"])

    def test_model_cannot_flip_operations(self):
        claim = {"type": "operations_ok", "text": "Nha mang da on.", "evidence": ["EV-khongco"]}
        r = self.run_on(source(), ScriptedProvider([{"type": "final", "report": {"claims": [claim]}}]))
        self.assertEqual(r["conclusions"]["operations"], "chua_du_bang_chung")

    def test_attach_is_not_an_agent_tool(self):
        box = Toolbox(source(), IID)
        self.assertFalse([n for n in box.registry if "attach" in n or "link" in n])
        self.assertEqual(box.call("attach", {})["status"], "denied")


class MatchLevels(unittest.TestCase):
    def setUp(self):
        data = source().data
        self.incident, self.candidate = data["incident"], data["command_candidates"][0]

    def test_levels(self):
        c = self.candidate
        self.assertEqual(links.classify(self.incident, MISSING_ID, [c]), "exact")
        self.assertEqual(links.classify(self.incident, MISSING_ID, []), "not_found")
        self.assertEqual(links.classify(self.incident, MISSING_ID, [c], unavailable=True), "unavailable")
        self.assertEqual(links.classify(self.incident, MISSING_ID, [c, c]), "ambiguous")
        self.assertEqual(links.classify(self.incident, MISSING_ID, [c, {**c, "incident_id": "INC-KHAC"}]),
                         "ambiguous")
        self.assertEqual(links.classify(self.incident, MISSING_ID, [{**c, "farm_key": "greenhouse_j"}]),
                         "ambiguous")
        self.assertEqual(links.classify(self.incident, "ma-khong-co-trong-ho-so", [c]), "probable")


@unittest.skipUnless(URI, "cần MongoDB cục bộ (AGENT_MONGO_TEST_URI)")
class LinkIntegration(Base):
    def setUp(self):
        super().setUp()
        from pymongo import MongoClient

        ms.check_uri(URI)
        client = MongoClient(URI, serverSelectionTimeoutMS=4000, tz_aware=True)
        name = f"agent_test_{uuid.uuid4().hex[:8]}"
        self.db = client[name]
        self.addCleanup(lambda: (client.drop_database(name), client.close()))
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        incident = data["incident"]
        for key in ("opened_at", "detected_at", "recovered_at"):
            incident[key] = parse_time(incident[key])
        self.db["operational_incidents"].insert_one(incident)
        self.db["action_ledger"].insert_many(data["action_ledger"])
        self.db["operational_decisions"].insert_one(
            {"_id": MISSING_ID, "incident_id": IID, "farm_key": "greenhouse_a", "node_id": 2,
             "created_at": parse_time(data["command_candidates"][0]["at"])})
        self.db["telemetry"].insert_many([
            {"timestamp": parse_time(t), "readings": {"soil_hum": v},
             "meta": {"farm_key": "greenhouse_a", "node_id": 2, "measurement_type": "node"}}
            for t, v in data["telemetry"]])
        # một nhà màng khác cùng thời điểm: không được lẫn vào
        self.db["telemetry"].insert_one({"timestamp": incident["opened_at"] + timedelta(minutes=1),
                                         "readings": {"soil_hum": 99.0},
                                         "meta": {"farm_key": "greenhouse_b", "node_id": 2, "measurement_type": "node"}})
        links.ensure_indexes(self.db)

    def missing_items(self):
        r = self.run_on_db()
        return r, [m["item"] for m in r["missing_evidence"]]

    def run_on_db(self):
        return self.run_on(ms.MongoSource(self.db, IID))

    def test_find_attach_rerun_detach(self):
        before = self.db["operational_incidents"].find_one({"_id": IID})
        r, items = self.missing_items()
        self.assertIn("command_id_not_in_ledger", items)
        self.assertIn("(8 mẫu)", r["summary"]["su_viec"])
        self.assertIn("(16 mẫu)", r["summary"]["su_viec"])
        gap = next(m for m in r["missing_evidence"] if m["item"] == "command_id_not_in_ledger")
        self.assertEqual(gap["match_level"], "exact")
        candidates = ms.MongoSource(self.db, IID).section("command_candidates")
        incident = ms.MongoSource(self.db, IID).section("incident")

        self.assertEqual(links.attach(self.db, incident, MISSING_ID, candidates), "attached")
        self.assertEqual(links.attach(self.db, incident, MISSING_ID, candidates), "already_linked")
        r, items = self.missing_items()
        self.assertNotIn("command_id_not_in_ledger", items)
        self.assertEqual(r["conclusions"]["operations"], "chua_du_bang_chung")  # HOLD vẫn chưa xác minh
        self.assertIn("lệnh HOLD chưa có mốc xác minh", r["operations_reasons"])
        self.assertEqual(self.db["operational_incidents"].find_one({"_id": IID}), before)

        self.assertFalse(links.detach(self.db, IID, "operational_decisions", MISSING_ID, "ky su", ""))
        self.assertTrue(links.detach(self.db, IID, "operational_decisions", MISSING_ID, "ky su", "gan thu"))
        self.assertIn("command_id_not_in_ledger", self.missing_items()[1])
        self.assertEqual(self.db[links.LINKS].count_documents({}), 1)  # vẫn còn dấu vết

    def test_probable_needs_a_person_and_ambiguous_is_refused(self):
        incident = ms.MongoSource(self.db, IID).section("incident")
        candidate = ms.MongoSource(self.db, IID).section("command_candidates")[0]
        other = {**candidate, "command_id": "khac"}
        self.assertEqual(links.attach(self.db, incident, "khac", [other]), "needs_approval")
        self.assertEqual(links.attach(self.db, incident, MISSING_ID, [candidate, candidate]), "refused:ambiguous")
        self.assertEqual(self.db[links.LINKS].count_documents({}), 0)


if __name__ == "__main__":
    unittest.main()
